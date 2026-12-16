-- Run once in the SQL Editor of the trial's Supabase project.
create table if not exists public.agriai07_records (
    kind text not null check (kind in (
        'image','plot','observation','run','plant','photo_assignment','review','review_queue','approval'
    )),
    id text not null,
    scope text not null default '',
    photo_id text not null default '',
    stamp text not null,
    body jsonb not null check (jsonb_typeof(body) = 'object'),
    primary key (kind, id)
);

create index if not exists agriai07_scope_idx
    on public.agriai07_records(kind, scope, stamp desc, id desc);
create index if not exists agriai07_photo_idx
    on public.agriai07_records(kind, photo_id, stamp desc, id desc);
create index if not exists agriai07_stamp_idx
    on public.agriai07_records(kind, stamp desc, id desc);

alter table public.agriai07_records enable row level security;
revoke all on public.agriai07_records from anon, authenticated;
grant select, insert, update on public.agriai07_records to service_role;

insert into storage.buckets (id, name, public)
values ('agriai07-private', 'agriai07-private', false)
on conflict (id) do update set public = false;
