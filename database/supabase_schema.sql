-- Run once in Supabase Dashboard > SQL Editor for your project.
-- This stores only documentary scripts and metadata, never rendered videos or API keys.

create table if not exists public.user_projects (
    id uuid primary key,
    owner_id uuid not null references auth.users (id) on delete cascade,
    name text not null check (char_length(name) between 1 and 160),
    script jsonb not null check (jsonb_typeof(script) = 'array'),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create index if not exists user_projects_owner_updated_idx
    on public.user_projects (owner_id, updated_at desc);

create or replace function public.set_user_projects_updated_at()
returns trigger
language plpgsql
as $$
begin
    new.updated_at = now();
    return new;
end;
$$;

drop trigger if exists user_projects_updated_at on public.user_projects;
create trigger user_projects_updated_at
    before update on public.user_projects
    for each row execute function public.set_user_projects_updated_at();

alter table public.user_projects enable row level security;

drop policy if exists "Users can read their own projects" on public.user_projects;
create policy "Users can read their own projects"
    on public.user_projects for select to authenticated
    using ((select auth.uid()) = owner_id);

drop policy if exists "Users can create their own projects" on public.user_projects;
create policy "Users can create their own projects"
    on public.user_projects for insert to authenticated
    with check ((select auth.uid()) = owner_id);

drop policy if exists "Users can update their own projects" on public.user_projects;
create policy "Users can update their own projects"
    on public.user_projects for update to authenticated
    using ((select auth.uid()) = owner_id)
    with check ((select auth.uid()) = owner_id);

drop policy if exists "Users can delete their own projects" on public.user_projects;
create policy "Users can delete their own projects"
    on public.user_projects for delete to authenticated
    using ((select auth.uid()) = owner_id);

revoke all on public.user_projects from anon, public;
grant select, insert, update, delete on public.user_projects to authenticated;

-- A compact profile table keeps names and a small JPEG avatar separate from
-- auth tokens. The app limits avatars to 256x256 before uploading base64 data.
create table if not exists public.user_profiles (
    user_id uuid primary key references auth.users (id) on delete cascade,
    first_name text not null default '' check (char_length(first_name) <= 80),
    last_name text not null default '' check (char_length(last_name) <= 80),
    avatar_data text not null default '' check (char_length(avatar_data) <= 1000000),
    updated_at timestamptz not null default now()
);

create or replace function public.set_user_profiles_updated_at()
returns trigger
language plpgsql
as $$
begin
    new.updated_at = now();
    return new;
end;
$$;

drop trigger if exists user_profiles_updated_at on public.user_profiles;
create trigger user_profiles_updated_at
    before update on public.user_profiles
    for each row execute function public.set_user_profiles_updated_at();

alter table public.user_profiles enable row level security;

drop policy if exists "Users can read their own profile" on public.user_profiles;
create policy "Users can read their own profile"
    on public.user_profiles for select to authenticated
    using ((select auth.uid()) = user_id);

drop policy if exists "Users can create their own profile" on public.user_profiles;
create policy "Users can create their own profile"
    on public.user_profiles for insert to authenticated
    with check ((select auth.uid()) = user_id);

drop policy if exists "Users can update their own profile" on public.user_profiles;
create policy "Users can update their own profile"
    on public.user_profiles for update to authenticated
    using ((select auth.uid()) = user_id)
    with check ((select auth.uid()) = user_id);

revoke all on public.user_profiles from anon, public;
grant select, insert, update on public.user_profiles to authenticated;
