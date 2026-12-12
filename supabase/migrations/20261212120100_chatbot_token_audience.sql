create or replace function public.chatbot_token_audience(event jsonb)
returns jsonb
language sql stable security definer set search_path = ''
as $$
  select case when exists (
    select 1 from app_private.chatbot_clients c where c.id = event #>> '{claims,client_id}'
  ) then jsonb_set(event, '{claims,aud}', to_jsonb('https://426800.vercel.app/api/mcp'::text))
  else event end
$$;
revoke all on function public.chatbot_token_audience(jsonb) from public, anon, authenticated;
grant execute on function public.chatbot_token_audience(jsonb) to supabase_auth_admin;
