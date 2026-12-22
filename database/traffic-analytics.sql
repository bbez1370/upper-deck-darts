-- Apply only after the visitor-analytics PR is approved. Supabase Postgres.
begin;

create schema league_traffic_private;
revoke all on schema league_traffic_private from public, anon, authenticated;

-- Only random browser/session IDs, a fixed page category and an hour bucket.
-- No account IDs, IP addresses, referrers, query strings or user agents.
create table public.league_traffic_page_views (
    event_id uuid primary key,
    visitor_id uuid not null,
    visit_id uuid not null,
    page text not null check (page in (
      'Home','Standings','Player Stats','Player Profiles','Team Profiles',
      'Schedule & Results','Analytics Center','Community','League Info','Registration'
    )),
    recorded_hour timestamptz not null default date_trunc('hour', now())
);
create index league_traffic_hour_idx on public.league_traffic_page_views (recorded_hour);
alter table public.league_traffic_page_views enable row level security;
revoke all on public.league_traffic_page_views from public, anon, authenticated;
grant insert (event_id, visitor_id, visit_id, page)
  on public.league_traffic_page_views to anon, authenticated;
grant select on public.league_traffic_page_views to authenticated;
create policy traffic_public_insert on public.league_traffic_page_views
  for insert to anon, authenticated with check (true);
create policy traffic_moderator_read on public.league_traffic_page_views
  for select to authenticated using (
    exists (select 1 from public.board_moderators where user_id = (select auth.uid()))
  );

-- Private deduplication ledger: one visit regardless of page count.
create table league_traffic_private.visits (
    visit_id uuid primary key
);
alter table league_traffic_private.visits enable row level security;
revoke all on league_traffic_private.visits from public, anon, authenticated;

create table public.league_traffic_totals (
    singleton boolean primary key default true check (singleton),
    visits bigint not null default 0
);
insert into public.league_traffic_totals (singleton) values (true);
alter table public.league_traffic_totals enable row level security;
revoke all on public.league_traffic_totals from public, anon, authenticated;
grant select on public.league_traffic_totals to anon, authenticated;
create policy traffic_public_total on public.league_traffic_totals
  for select to anon, authenticated using (true);

-- The lifetime page-view total is only readable by moderators.
create table public.league_traffic_view_totals (
    singleton boolean primary key default true check (singleton),
    page_views bigint not null default 0
);
insert into public.league_traffic_view_totals (singleton) values (true);
alter table public.league_traffic_view_totals enable row level security;
revoke all on public.league_traffic_view_totals from public, anon, authenticated;
grant select on public.league_traffic_view_totals to authenticated;
create policy traffic_moderator_total on public.league_traffic_view_totals
  for select to authenticated using (
    exists (select 1 from public.board_moderators where user_id = (select auth.uid()))
  );

-- A trigger, not a callable public RPC, maintains atomic lifetime totals.
create function league_traffic_private.count_view()
returns trigger language plpgsql security definer set search_path = ''
as $$
declare is_new integer;
begin
    insert into league_traffic_private.visits (visit_id)
      values (new.visit_id) on conflict do nothing;
    get diagnostics is_new = row_count;
    update public.league_traffic_totals
       set visits = visits + is_new where singleton and is_new = 1;
    update public.league_traffic_view_totals set page_views = page_views + 1 where singleton;
    return new;
end;
$$;
revoke all on function league_traffic_private.count_view() from public, anon, authenticated;
create trigger league_traffic_count after insert on public.league_traffic_page_views
  for each row execute function league_traffic_private.count_view();

-- Invoker privileges + RLS enforce the same existing officer membership rule.
-- Results are server-side aggregates; no client-side event pagination.
create function public.league_traffic_summary()
returns jsonb language plpgsql stable security invoker set search_path = ''
as $$
declare result jsonb;
begin
  if auth.uid() is null or not exists (
    select 1 from public.board_moderators where user_id = auth.uid()
  ) then
    raise exception 'Moderator access required' using errcode = '42501';
  end if;
  with bounds as (
    select (now() at time zone 'America/New_York')::date as today
  ), recent as (
    select visitor_id, visit_id, page,
           recorded_hour at time zone 'America/New_York' as local_hour
    from public.league_traffic_page_views, bounds
    where recorded_hour >= ((today - 29)::timestamp at time zone 'America/New_York')
      and recorded_hour < ((today + 1)::timestamp at time zone 'America/New_York')
  ), periods as (
    select label, count(distinct r.visit_id) visits, count(r.page) page_views,
           count(distinct r.visitor_id) unique_visitors
    from bounds cross join (values ('today',0),('week',6),('month',29)) p(label,days)
    left join recent r on r.local_hour::date >= today - p.days
    group by label
  ), daily as (
    select d.day::date as day, count(distinct r.visit_id) visits,
           count(r.page) page_views, count(distinct r.visitor_id) unique_visitors
    from bounds cross join lateral generate_series(
      (today-29)::timestamp, today::timestamp, interval '1 day'
    ) d(day)
    left join recent r on r.local_hour::date = d.day::date group by d.day
  ), popular as (
    select page, count(*) page_views, count(distinct visit_id) visits
    from recent group by page
  ), weekdays as (
    select d.n, count(distinct r.visit_id) visits, count(r.page) page_views
    from generate_series(1,7) d(n)
    left join recent r on extract(isodow from r.local_hour)=d.n group by d.n
  ), wednesdays as (
    select count(distinct visit_id) filter (where extract(isodow from local_hour)=3) visits,
      count(*) filter (where extract(isodow from local_hour)=3) page_views,
      count(distinct visitor_id) filter (where extract(isodow from local_hour)=3) unique_visitors,
      count(distinct visit_id) filter (where extract(isodow from local_hour)=3
        and extract(hour from local_hour)>=18) evening_visits,
      count(*) filter (where extract(isodow from local_hour)=3
        and extract(hour from local_hour)>=18) evening_page_views
    from recent
  )
  select jsonb_build_object(
    'periods', (select jsonb_object_agg(label, to_jsonb(periods)-'label') from periods),
    'daily', (select jsonb_agg(to_jsonb(daily) order by day) from daily),
    'popular', coalesce((select jsonb_agg(to_jsonb(popular) order by page_views desc, page) from popular),'[]'::jsonb),
    'weekdays', (select jsonb_agg(to_jsonb(weekdays) order by n) from weekdays),
    'wednesday', (select to_jsonb(wednesdays) from wednesdays),
    'totals', (select jsonb_build_object('visits',t.visits,'page_views',v.page_views)
       from public.league_traffic_totals t cross join public.league_traffic_view_totals v),
    'today', (select today from bounds)
  ) into result;
  return result;
end;
$$;
revoke all on function public.league_traffic_summary() from public, anon, authenticated;
grant execute on function public.league_traffic_summary() to authenticated;

commit;
