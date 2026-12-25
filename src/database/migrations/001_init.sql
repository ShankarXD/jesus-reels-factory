-- Core schema. Every state transition the factory relies on lives here, never on a runner's disk.
create extension if not exists pgcrypto;

create table stories (
  id uuid primary key default gen_random_uuid(),
  kind text not null check (kind in ('series','standalone')),
  category text not null,
  title text not null,
  premise text not null default '',
  theme text not null, setting text not null default '', protagonist text not null default '', twist text not null default '',
  scripture_ref text,                                   -- set only for retellings of a biblical passage
  planned_parts int not null default 1 check (planned_parts between 1 and 8),
  plan jsonb not null default '{}',
  seed_id text unique,                                  -- idea from config/bank: the database refuses to use one twice
  look jsonb not null default '{}',                     -- art style, Jesus design and caption style of this story
  status text not null default 'active' check (status in ('active','completed','abandoned')),
  created_at timestamptz not null default now(), completed_at timestamptz
);
create index stories_active_idx on stories (created_at) where status = 'active';
create index stories_recent_idx on stories (created_at desc);

create table episodes (
  id uuid primary key default gen_random_uuid(),
  story_id uuid not null references stories(id) on delete cascade,
  number int not null check (number >= 1),
  is_final boolean not null default false,
  title text not null default '',
  script jsonb, summary text not null default '', lesson text not null default '',
  caption text not null default '', hashtags text[] not null default '{}',
  hook text not null default '', cover_text text not null default '',
  status text not null default 'planned' check (status in ('planned','scripted','rendered','failed')),
  order_override boolean not null default false,        -- administrator-approved gap in the series order
  retry_count int not null default 0, next_attempt_at timestamptz, last_error text,
  created_at timestamptz not null default now(), updated_at timestamptz not null default now(),
  unique (story_id, number)
);
create index episodes_status_idx on episodes (status, next_attempt_at);

create table characters (
  id uuid primary key default gen_random_uuid(),
  story_id uuid not null references stories(id) on delete cascade,
  key text not null, name text not null, role text not null default '',
  visual_dna text not null, personality text not null default '', relationships text not null default '',
  voice text not null, reference_path text,
  created_at timestamptz not null default now(),
  unique (story_id, key)
);

create table story_bible (
  story_id uuid primary key references stories(id) on delete cascade,
  bible jsonb not null default '{}', version int not null default 1,
  updated_at timestamptz not null default now()
);

create table content_queue (
  id bigint generated always as identity primary key,
  episode_id uuid not null unique references episodes(id) on delete cascade,
  status text not null check (status in ('awaiting_approval','held','ready','publishing','published','failed','rejected')),
  retry_count int not null default 0, next_attempt_at timestamptz, last_error text,
  approved_at timestamptz, created_at timestamptz not null default now(), updated_at timestamptz not null default now()
);
create index content_queue_status_idx on content_queue (status, id);

create table generated_scenes (
  id bigint generated always as identity primary key,
  episode_id uuid not null references episodes(id) on delete cascade,
  idx int not null, prompt text not null, image_path text, clip_path text,
  image_provider text, motion_provider text, status text not null default 'pending'
    check (status in ('pending','image_ready','done','fallback','failed')),
  error text, updated_at timestamptz not null default now(),
  unique (episode_id, idx)
);

create table generated_videos (
  id bigint generated always as identity primary key,
  episode_id uuid not null unique references episodes(id) on delete cascade,
  storage_path text not null, thumb_path text, sha256 text not null unique,
  duration numeric(6,2) not null, width int not null, height int not null, bytes bigint not null,
  qc jsonb not null default '{}', purged_at timestamptz, created_at timestamptz not null default now()
);

create table publishing_history (
  id bigint generated always as identity primary key,
  episode_id uuid not null references episodes(id) on delete cascade,
  page_id text not null, fb_video_id text, permalink text, caption text not null,
  state text not null default 'started' check (state in ('started','uploaded','finishing','published','failed','needs_review')),
  error text, started_at timestamptz not null default now(), published_at timestamptz, updated_at timestamptz not null default now()
);
-- The database itself refuses a second live publication of one episode to one Page.
create unique index one_live_publication on publishing_history (episode_id, page_id) where state <> 'failed';
create index publishing_recent_idx on publishing_history (published_at desc) where state = 'published';

create table publishing_schedule (
  id int generated always as identity primary key,
  slot time not null unique, enabled boolean not null default true
);

create table reel_metrics (
  episode_id uuid not null references episodes(id) on delete cascade,
  captured_on date not null default current_date, metrics jsonb not null,
  plays bigint not null default 0, avg_watch_ms int not null default 0,
  shares int not null default 0, comments int not null default 0, reactions int not null default 0,
  primary key (episode_id, captured_on)
);

create table api_logs (
  id bigint generated always as identity primary key,
  service text not null, operation text not null, status int, ok boolean not null,
  duration_ms int, cost_usd numeric(10,5) not null default 0, units numeric(12,2) not null default 0,
  error text, created_at timestamptz not null default now()
);
create index api_logs_recent_idx on api_logs (service, created_at desc);

create table settings (key text primary key, value jsonb not null, updated_at timestamptz not null default now());

-- Supabase exposes the public schema over HTTP. RLS with no policies shuts that door completely.
do $$ declare t text; begin
  for t in select tablename from pg_tables where schemaname='public' loop
    execute format('alter table public.%I enable row level security', t);
  end loop;
  if exists (select 1 from pg_roles where rolname='anon') then
    execute 'revoke all on all tables in schema public from anon, authenticated';
    execute 'alter default privileges in schema public revoke all on tables from anon, authenticated';
  end if;
end $$;
