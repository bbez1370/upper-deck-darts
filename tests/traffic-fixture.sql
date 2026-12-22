-- Disposable PostgreSQL only: mimic the relevant existing Supabase permissions.
create role anon nologin;
create role authenticated nologin;
create schema auth;
create function auth.uid() returns uuid language sql stable as
$$ select nullif(current_setting('request.jwt.claim.sub',true),'')::uuid $$;
grant usage on schema auth to authenticated, anon;
grant execute on function auth.uid() to authenticated, anon;
create table public.board_moderators (user_id uuid primary key);
alter table public.board_moderators enable row level security;
grant select on public.board_moderators to authenticated;
create policy own_moderator on public.board_moderators for select to authenticated
  using (user_id=auth.uid());
insert into public.board_moderators values ('00000000-0000-4000-8000-000000000001');
