begin;
create table if not exists public.agriai09_research_head (
    id smallint primary key check (id = 1),
    revision text not null check (revision ~ '^[a-f0-9]{32}$'),
    digest text not null check (digest ~ '^[a-f0-9]{64}$')
);
alter table public.agriai09_research_head enable row level security;
revoke all on public.agriai09_research_head from public, anon, authenticated, service_role;
grant select, insert, update on public.agriai09_research_head to service_role;
notify pgrst, 'reload schema';
commit;
