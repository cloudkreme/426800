create table app_private.chatbot_game_grants (
  user_id uuid not null references auth.users(id) on delete cascade,
  client_id text not null references app_private.chatbot_clients(id) on delete cascade,
  primary key (user_id, client_id)
);
alter table app_private.chatbot_game_grants enable row level security;
revoke all on app_private.chatbot_game_grants from public, anon, authenticated;

create function public.chatbot_set_game_access(p_client text, p_allow boolean)
returns void language plpgsql security definer set search_path = '' as $$
begin
  if not public.session_ok() or p_allow is null or not exists (
    select 1 from app_private.chatbot_clients where id = p_client
  ) then raise exception 'Approved device required' using errcode = '42501'; end if;
  if p_allow then
    insert into app_private.chatbot_game_grants values (auth.uid(), p_client) on conflict do nothing;
  else
    delete from app_private.chatbot_game_grants where user_id = auth.uid() and client_id = p_client;
  end if;
end
$$;

create or replace function public.chatbot_preset_access_options()
returns jsonb language plpgsql stable security definer set search_path = '' as $$
begin
  if not public.session_ok() then raise exception 'Approved device required' using errcode = '42501'; end if;
  return (
    select coalesce(jsonb_agg(jsonb_build_object('clientId', c.id, 'canWrite', p.user_id is not null,
      'canEditGame', g.user_id is not null) order by c.id), '[]'::jsonb)
    from app_private.chatbot_clients c
    left join app_private.chatbot_preset_grants p on p.client_id = c.id and p.user_id = auth.uid()
    left join app_private.chatbot_game_grants g on g.client_id = c.id and g.user_id = auth.uid()
  );
end
$$;

create function public.chatbot_game_state()
returns jsonb language plpgsql stable security definer set search_path = '' as $$
declare
  account_id uuid := app_private.chatbot_preset_account();
  can_edit boolean := exists (select 1 from app_private.chatbot_game_grants g
    where g.user_id=account_id and g.client_id=auth.jwt()->>'client_id');
begin
  return jsonb_build_object('canEditGame',can_edit,
    'data', (select coalesce(jsonb_object_agg(d.k,
      case when d.k='wh_adapt_v1' then d.v - 'note' - 'noteIds' - 'ood' else d.v end),'{}'::jsonb)
      from public.user_data d where d.user_id=account_id and (
        d.k in ('wh_bans_v1','wh_cfg_v2','wh_gm','wh_len','wh_ranked','wh_adapt_v1',
          'wh_bl_v1','wh_valid_v1','wh_kbcfg_v1','wh_kbign_v1','wh_discord_candidates_v1')
        or (can_edit and d.k='wh_notes_v1'))));
end
$$;

create function app_private.chatbot_get_locked(p_user uuid, p_key text, p_default jsonb)
returns jsonb language plpgsql set search_path = '' as $$
declare result jsonb;
begin
  insert into public.user_data(user_id,k,v) values (p_user,p_key,p_default) on conflict do nothing;
  select v into result from public.user_data where user_id = p_user and k = p_key for update;
  return result;
end
$$;

create function app_private.chatbot_put(p_user uuid, p_key text, p_value jsonb)
returns void language sql set search_path = '' as $$
  update public.user_data set v=p_value, updated_at=clock_timestamp()
    where user_id=p_user and k=p_key and v is distinct from p_value;
$$;
revoke all on function app_private.chatbot_get_locked(uuid,text,jsonb) from public, anon, authenticated;
revoke all on function app_private.chatbot_put(uuid,text,jsonb) from public, anon, authenticated;

create table app_private.chatbot_device_commands (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  client_id text not null,
  command text not null check (command in ('reset','simpan match','putus rantai','afk','hide','catatan','buka blacklist','buka valid')),
  created_at timestamptz not null default now(),
  status text not null default 'pending' check (status in ('pending','claimed','done','cancelled','failed'))
);
create index chatbot_device_commands_owner on app_private.chatbot_device_commands(user_id,created_at desc);
alter table app_private.chatbot_device_commands enable row level security;
revoke all on app_private.chatbot_device_commands from public, anon, authenticated;

create function public.chatbot_game_edit(p_op text, p_items text[] default '{}', p_value text default null, p_target text default null)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare
  account_id uuid := app_private.chatbot_preset_account();
  client text := auth.jwt()->>'client_id';
  item text;
  action text;
  changes jsonb;
  key text;
  old jsonb;
  a jsonb;
  b jsonb;
  c jsonb;
  base_words text[];
  changed text[] := '{}';
  stamp bigint := floor(extract(epoch from clock_timestamp()) * 1000);
  note_key text;
  job record;
  side text;
  slots jsonb;
  hits jsonb;
begin
  perform 1 from app_private.chatbot_game_grants g where g.user_id=account_id and g.client_id=client for key share;
  if not found then raise exception 'Game write permission required' using errcode='42501'; end if;
  perform pg_advisory_xact_lock(hashtextextended(account_id::text,760426800));
  if p_items is null or cardinality(p_items)>100 or exists (
    select from unnest(p_items) i where i is null or i !~ '^[a-z]{1,128}$'
  ) then raise exception 'Invalid items' using errcode='22023'; end if;
  select coalesce(array_agg(value order by pos),'{}') into p_items
    from (select value,min(pos) pos from unnest(p_items) with ordinality s(value,pos) group by value) unique_items;

  if p_op in ('words_add','words_remove','words_replace') then
    if cardinality(p_items)=0 or exists (select from unnest(p_items) i where length(i)<2)
      or (p_op='words_replace' and (cardinality(p_items)<>1 or p_value is null or p_value !~ '^[a-z]{2,128}$'))
    then raise exception 'Invalid words' using errcode='22023'; end if;
    a := app_private.chatbot_get_locked(account_id,'wh_custom_v1','[]');
    b := app_private.chatbot_get_locked(account_id,'wh_baseov_v1','{"rm":[],"add":[]}');
    changes := app_private.chatbot_get_locked(account_id,'wh_entry_changes_v1','{}');
    select coalesce(array_agg(distinct w),'{}') into base_words
    from public.dict_meta m join public.dict_chunks d on d.ver=m.current_ver
    cross join lateral unnest(string_to_array(replace(d.words,chr(13),''),chr(10))) w
    where m.id=1 and w=any(case when p_op='words_replace' then array_append(p_items,p_value) else p_items end);
    if p_op='words_replace' and (p_value=p_items[1] or a ? p_value or (b->'add') ? p_value
      or (p_value=any(base_words) and not (b->'rm') ? p_value))
    then raise exception 'Replacement word already exists' using errcode='22023'; end if;
    foreach item in array p_items loop
      if p_op='words_add' then
        if a ? item or (b->'add') ? item or (item=any(base_words) and not (b->'rm') ? item) then continue; end if;
        a := a || jsonb_build_array(item);
        action := 'added';
      else
        if not (a ? item or (b->'add') ? item or (item=any(base_words) and not (b->'rm') ? item)) then continue; end if;
        if p_op='words_replace' then
          if a ? item then a := a || jsonb_build_array(p_value); end if;
          if (b->'add') ? item or item=any(base_words) then
            if p_value=any(base_words) then b := jsonb_set(b,'{rm}',(b->'rm') - p_value);
            else b := jsonb_set(b,'{add}',(b->'add') || jsonb_build_array(p_value)); end if;
          end if;
        end if;
        a := a - item;
        b := jsonb_set(b,'{add}',(b->'add') - item);
        if item=any(base_words) and not (b->'rm') ? item then
          b := jsonb_set(b,'{rm}',(b->'rm') || jsonb_build_array(item));
        end if;
        action := 'removed';
      end if;
      changed := array_append(changed,item);
      key := 'word:' || item;
      changes := jsonb_set(changes,array[key],jsonb_build_object('action',action,'ts',stamp,
        'history',coalesce(changes #> array[key,'history'],'{}') || jsonb_build_object(action,stamp)));
    end loop;
    if p_op='words_replace' and cardinality(changed)>0 then
      key := 'word:'||p_value;
      changes := jsonb_set(changes,array[key],jsonb_build_object('action','added','ts',stamp,
        'history',coalesce(changes #> array[key,'history'],'{}') || jsonb_build_object('added',stamp)));
    end if;
    perform app_private.chatbot_put(account_id,'wh_custom_v1',a);
    perform app_private.chatbot_put(account_id,'wh_baseov_v1',b);
    perform app_private.chatbot_put(account_id,'wh_entry_changes_v1',changes);
    return jsonb_build_object('changed',changed,'replacement',case when p_op='words_replace' and cardinality(changed)>0 then p_value end);
  end if;

  if p_op='trap_status' then
    if p_value is null or p_value not in ('blacklist','valid','unchecked','unblacklist','remove_valid')
      or cardinality(p_items)=0 or exists (select from unnest(p_items) i where length(i)>7)
    then raise exception 'Invalid trap status' using errcode='22023'; end if;
    a := app_private.chatbot_get_locked(account_id,'wh_bl_v1','[]');
    b := app_private.chatbot_get_locked(account_id,'wh_valid_v1','[]');
    c := app_private.chatbot_get_locked(account_id,'wh_conf_v1','{}');
    hits := app_private.chatbot_get_locked(account_id,'wh_blhit_v1','{}');
    changes := app_private.chatbot_get_locked(account_id,'wh_entry_changes_v1','{}');
    foreach item in array p_items loop
      action := case when a ? item then 'blacklist' when b ? item then 'valid' else 'unchecked' end;
      if (p_value='unblacklist' and not a ? item) or (p_value='remove_valid' and not b ? item) then continue; end if;
      if p_value <> 'remove_valid' then a := a - item; end if;
      if p_value <> 'unblacklist' then b := b - item; end if;
      if p_value='blacklist' then a := a || jsonb_build_array(item);
      elsif p_value='valid' then
        b := b || jsonb_build_array(item);
        c := jsonb_set(c,array[item],to_jsonb(greatest(1,coalesce((c->>item)::integer,0))));
      elsif p_value in ('unchecked','remove_valid') then c := c - item;
      end if;
      hits := hits - item;
      key := 'trap:' || item;
      if action is distinct from (case when a ? item then 'blacklist' when b ? item then 'valid' else 'unchecked' end) then
        action := case when a ? item then 'blacklist' when b ? item then 'valid' else 'unchecked' end;
        changed := array_append(changed,item);
        changes := jsonb_set(changes,array[key],jsonb_build_object('action',action,'ts',stamp,
          'history',coalesce(changes #> array[key,'history'],'{}') || jsonb_build_object(action,stamp)));
      end if;
    end loop;
    perform app_private.chatbot_put(account_id,'wh_bl_v1',a);
    perform app_private.chatbot_put(account_id,'wh_valid_v1',b);
    perform app_private.chatbot_put(account_id,'wh_conf_v1',c);
    perform app_private.chatbot_put(account_id,'wh_blhit_v1',hits);
    perform app_private.chatbot_put(account_id,'wh_entry_changes_v1',changes);
    return jsonb_build_object('changed',changed,'status',p_value);
  end if;

  if p_op in ('ban_add','ban_remove','ban_replace','ban_clear') then
    if p_target is null or p_target not in ('me','opp','def','both','any')
      or (p_target='any' and p_op<>'ban_add') or (p_target='both' and p_op='ban_replace') or exists (select from unnest(p_items) i where length(i)>7)
    then raise exception 'Invalid ban side or prefix' using errcode='22023'; end if;
    a := app_private.chatbot_get_locked(account_id,'wh_bans_v1','{"me":[],"opp":[],"def":[]}');
    if p_target='any' then
      b := coalesce(a->'me','[]');
      c := coalesce(a->'opp','[]');
      b := b - ''; c := c - '';
      foreach item in array p_items loop
        if (b ? item) or (c ? item) then continue; end if;
        if jsonb_array_length(c)<8 then c := c || jsonb_build_array(item);
        elsif jsonb_array_length(b)<8 then b := b || jsonb_build_array(item);
        else raise exception 'Maximum 8 bans per list' using errcode='22023';
        end if;
      end loop;
      a := jsonb_set(jsonb_set(a,'{me}',b),'{opp}',c);
    else
      foreach side in array (case when p_target='both' then array['me','opp'] else array[p_target] end) loop
        old := coalesce(a->side,'[]'::jsonb);
        if p_op='ban_clear' then slots := '[]';
        elsif p_op='ban_replace' then slots := to_jsonb(p_items);
        elsif p_op='ban_remove' then slots := old - p_items;
        else
          slots := old;
          foreach item in array p_items loop
            if not slots ? item then slots := slots || jsonb_build_array(item); end if;
          end loop;
        end if;
        select coalesce(jsonb_agg(value order by pos),'[]') into slots
          from jsonb_array_elements_text(slots) with ordinality s(value,pos) where value <> '';
        if jsonb_array_length(slots)>8 then raise exception 'Maximum 8 bans per list' using errcode='22023'; end if;
        a := jsonb_set(a,array[side],slots);
      end loop;
    end if;
    perform app_private.chatbot_put(account_id,'wh_bans_v1',a);
    return jsonb_build_object('bans',a);
  end if;

  if p_op='mode' then
    if p_value is null or p_value not in ('normal','brutal','ranked') or (p_target is not null and p_target not in ('5','6','7'))
    then raise exception 'Invalid game mode' using errcode='22023'; end if;
    a := app_private.chatbot_get_locked(account_id,'wh_gm','"brutal"');
    b := app_private.chatbot_get_locked(account_id,'wh_ranked','true');
    c := app_private.chatbot_get_locked(account_id,'wh_len','5');
    perform app_private.chatbot_put(account_id,'wh_gm',to_jsonb(case when p_value='normal' then 'normal' else 'brutal' end));
    perform app_private.chatbot_put(account_id,'wh_ranked',to_jsonb(p_value='ranked'));
    if p_target is not null then perform app_private.chatbot_put(account_id,'wh_len',to_jsonb(p_target::integer)); end if;
    return jsonb_build_object('mode',p_value,'rankedLength',coalesce(p_target::integer,(c #>> '{}')::integer));
  end if;

  if p_op in ('player','first','limit','unlimit','adaptive') then
    a := app_private.chatbot_get_locked(account_id,'wh_adapt_v1','{}');
    if p_op='player' then
      if p_value is null or p_value !~ '^[A-Za-z0-9_]{0,40}$' then raise exception 'Invalid player' using errcode='22023'; end if;
      a := jsonb_set(a,'{player}',to_jsonb(p_value));
    elsif p_op='first' then
      if p_value is null or p_value not in ('me','opp','') then raise exception 'Invalid side' using errcode='22023'; end if;
      a := jsonb_set(a,'{first}',to_jsonb(p_value));
    else
      if cardinality(p_items)=0 or exists (select from unnest(p_items) i where length(i)>7) then
        raise exception 'Invalid prefix' using errcode='22023';
      end if;
      key := case when p_op='adaptive' then 'manual' else 'lim' end;
      b := coalesce(a->key,'[]');
      if p_op='unlimit' then b := b - p_items;
      else
        foreach item in array p_items loop
          if not b ? item then b := b || jsonb_build_array(item); end if;
        end loop;
      end if;
      a := jsonb_set(a,array[key],b);
      if p_op='adaptive' then a := jsonb_set(a,'{on}','true'); end if;
    end if;
    perform app_private.chatbot_put(account_id,'wh_adapt_v1',a);
    return jsonb_build_object('operation',p_op,'items',p_items,'value',p_value);
  end if;

  if p_op='note' then
    if p_value is null or length(btrim(p_value)) not between 1 and 2000 or p_target is null or p_target not in ('match','standalone')
    then raise exception 'Invalid note' using errcode='22023'; end if;
    note_key := 'n' || replace(gen_random_uuid()::text,'-','');
    a := app_private.chatbot_get_locked(account_id,'wh_notes_v1','[]');
    perform app_private.chatbot_put(account_id,'wh_notes_v1', jsonb_build_array(jsonb_build_object(
      'id',note_key,'text',btrim(p_value),'ts',clock_timestamp(),'done',false,'mode','','col','#38bdf8','opp','')) || a);
    if p_target='match' then
      b := app_private.chatbot_get_locked(account_id,'wh_adapt_v1','{}');
      b := jsonb_set(jsonb_set(b,'{note}',coalesce(b->'note','[]') || jsonb_build_array(btrim(p_value))),
        '{noteIds}',coalesce(b->'noteIds','[]') || jsonb_build_array(note_key));
      perform app_private.chatbot_put(account_id,'wh_adapt_v1',b);
    end if;
    return jsonb_build_object('noteId',note_key,'attachedToMatch',p_target='match');
  end if;

  if p_op='device_command' then
    if p_value is null or p_value not in ('reset','simpan match','putus rantai','afk','hide','catatan','buka blacklist','buka valid')
    then raise exception 'Unknown device command' using errcode='22023'; end if;
    delete from app_private.chatbot_device_commands q where q.user_id=account_id and q.created_at<now() - interval '30 days';
    select id, status into job from app_private.chatbot_device_commands q
    where q.user_id=account_id and q.client_id=client and q.command=p_value and q.status='pending'
      and q.created_at>now() - interval '1 day' order by q.created_at desc limit 1;
    if not found then
      insert into app_private.chatbot_device_commands(user_id,client_id,command)
      values(account_id,client,p_value) returning id,status into job;
    end if;
    return jsonb_build_object('commandId',job.id,'status',job.status,'command',p_value);
  end if;

  raise exception 'Unknown account operation' using errcode='22023';
end
$$;

create function public.chatbot_device_queue()
returns jsonb language plpgsql stable security definer set search_path = '' as $$
begin
  if not public.session_ok() then raise exception 'Approved device required' using errcode = '42501'; end if;
  return (select coalesce(jsonb_agg(q),'[]') from (
    select j.id,j.command,j.status from app_private.chatbot_device_commands j
    join app_private.chatbot_game_grants g on g.user_id=j.user_id and g.client_id=j.client_id
    where j.user_id=auth.uid() and j.status='pending' and j.created_at>now() - interval '1 day'
    order by j.created_at limit 20
  ) q);
end
$$;

create function public.chatbot_device_resolve(p_id uuid,p_status text)
returns boolean language plpgsql security definer set search_path = '' as $$
begin
  if not public.session_ok() or p_status is null or p_status not in ('claimed','done','cancelled','failed')
  then raise exception 'Approved device required' using errcode = '42501'; end if;
  update app_private.chatbot_device_commands j set status=p_status
  where j.user_id=auth.uid() and j.id=p_id and j.created_at>now() - interval '1 day'
    and ((j.status='pending' and p_status in ('claimed','cancelled')) or (j.status='claimed' and p_status in ('done','failed')))
    and exists (select 1 from app_private.chatbot_game_grants g where g.user_id=j.user_id and g.client_id=j.client_id);
  return found;
end
$$;

create function public.chatbot_device_status()
returns jsonb language plpgsql stable security definer set search_path = '' as $$
declare account_id uuid := app_private.chatbot_preset_account();
begin
  return (select coalesce(jsonb_agg(q),'[]') from (
    select id,command,status,created_at from app_private.chatbot_device_commands
    where user_id=account_id and client_id=auth.jwt()->>'client_id' and created_at>now() - interval '1 day'
    order by created_at desc limit 20
  ) q);
end
$$;

revoke all on function public.chatbot_set_game_access(text,boolean), public.chatbot_game_state(),
  public.chatbot_game_edit(text,text[],text,text), public.chatbot_device_queue(),
  public.chatbot_device_resolve(uuid,text), public.chatbot_device_status() from public, anon;
grant execute on function public.chatbot_set_game_access(text,boolean), public.chatbot_game_state(),
  public.chatbot_game_edit(text,text[],text,text), public.chatbot_device_queue(),
  public.chatbot_device_resolve(uuid,text), public.chatbot_device_status() to authenticated;

create function public.chatbot_word_sources_ok()
returns boolean language plpgsql stable security definer set search_path = '' as $$
begin
  return app_private.chatbot_preset_account() is not null;
exception when insufficient_privilege then
  return false;
end
$$;
revoke all on function public.chatbot_word_sources_ok() from public, anon;
grant execute on function public.chatbot_word_sources_ok() to authenticated;

create policy chatbot_published_word_sources on storage.objects for select to authenticated
using (bucket_id='member-files' and name ~ '^sources/[a-z0-9-]+--(kata|tumbuhan|campuran)--[A-Za-z0-9_-]+[.]json$'
  and (select public.chatbot_word_sources_ok()));
