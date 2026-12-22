begin;
set local role anon;
insert into public.league_traffic_page_views(event_id,visitor_id,visit_id,page) values
 ('00000000-0000-4000-8000-000000000010','00000000-0000-4000-8000-000000000020','00000000-0000-4000-8000-000000000030','Home'),
 ('00000000-0000-4000-8000-000000000011','00000000-0000-4000-8000-000000000020','00000000-0000-4000-8000-000000000030','Standings'),
 ('00000000-0000-4000-8000-000000000012','00000000-0000-4000-8000-000000000020','00000000-0000-4000-8000-000000000031','Home');
do $$
begin
 if (select visits from public.league_traffic_totals) <> 2 then raise exception 'wrong visit total'; end if;
 begin
    perform * from public.league_traffic_view_totals;
    raise exception 'anonymous page-view total access allowed';
 exception when insufficient_privilege then null; end;
 begin
    perform * from public.league_traffic_page_views;
    raise exception 'anonymous raw access allowed';
 exception when insufficient_privilege then null; end;
 begin
    perform public.league_traffic_summary();
    raise exception 'anonymous summary access allowed';
 exception when insufficient_privilege then null; end;
 begin
    update public.league_traffic_totals set visits=999;
    raise exception 'anonymous total modification allowed';
 exception when insufficient_privilege then null; end;
 begin
    insert into public.league_traffic_page_views(event_id,visitor_id,visit_id,page,recorded_hour)
    values (gen_random_uuid(),gen_random_uuid(),gen_random_uuid(),'Home',now()-interval '100 days');
    raise exception 'anonymous timestamp spoof allowed';
 exception when insufficient_privilege then null; end;
 begin
    insert into public.league_traffic_page_views(event_id,visitor_id,visit_id,page)
    values (gen_random_uuid(),gen_random_uuid(),gen_random_uuid(),'Private player name');
    raise exception 'unexpected page accepted';
 exception when check_violation then null; end;
end $$;
reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-4000-8000-000000000099',true);
do $$
begin
 if (select count(*) from public.league_traffic_page_views) <> 0 then raise exception 'non-mod raw access'; end if;
 if (select count(*) from public.league_traffic_view_totals) <> 0 then raise exception 'non-mod total access'; end if;
 begin
    perform public.league_traffic_summary();
    raise exception 'non-mod summary allowed';
 exception when insufficient_privilege then null; end;
end $$;
select set_config('request.jwt.claim.sub','00000000-0000-4000-8000-000000000001',true);
do $$
declare s jsonb;
begin
 s := public.league_traffic_summary();
 if (s#>>'{totals,page_views}')::int <> 3 then raise exception 'wrong lifetime page views'; end if;
 if (s#>>'{periods,today,visits}')::int <> 2 or
    (s#>>'{periods,week,page_views}')::int <> 3 or
    (s#>>'{periods,month,unique_visitors}')::int <> 1 then
    raise exception 'incorrect period aggregates: %',s;
 end if;
 if jsonb_array_length(s->'daily') <> 30 or jsonb_array_length(s->'weekdays') <> 7 then
    raise exception 'missing zero-filled dates or weekdays';
 end if;
 if s#>>'{popular,0,page}' <> 'Home' then raise exception 'wrong popular section'; end if;
end $$;
reset role;
-- Add a known Wednesday at 7 PM Eastern within the rolling window.
insert into public.league_traffic_page_views(event_id,visitor_id,visit_id,page,recorded_hour)
select gen_random_uuid(),gen_random_uuid(),gen_random_uuid(),'Community',
  ((date_trunc('week',now() at time zone 'America/New_York') - interval '5 days'
      + interval '19 hours') at time zone 'America/New_York');
set local role authenticated;
do $$
declare s jsonb;
begin
 s := public.league_traffic_summary();
 if (s#>>'{wednesday,evening_visits}')::int < 1 or
    (s#>>'{wednesday,evening_page_views}')::int < 1 then
    raise exception 'Wednesday evening event missing: %',s;
 end if;
end $$;
rollback;
