insert into storage.buckets (id, name, public, file_size_limit)
values ('member-files', 'member-files', false, 52428800)
on conflict (id) do nothing;

create policy member_files_read on storage.objects for select to authenticated
using (bucket_id = 'member-files' and (select public.session_ok()));

create policy member_files_insert on storage.objects for insert to authenticated
with check (bucket_id = 'member-files' and (select public.is_admin()));

create policy member_files_replace on storage.objects for update to authenticated
using (bucket_id = 'member-files' and (select public.is_admin()))
with check (bucket_id = 'member-files' and (select public.is_admin()));

create policy member_files_delete on storage.objects for delete to authenticated
using (bucket_id = 'member-files' and (select public.is_admin()));
