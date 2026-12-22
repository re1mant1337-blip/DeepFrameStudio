-- DeepFrame Studio admin console migration.
-- Run in Supabase Dashboard > SQL Editor as the project owner.
-- The desktop app uses only the public key plus a signed-in admin account.

create table if not exists public.app_admins (
    user_id uuid primary key references auth.users (id) on delete cascade,
    created_at timestamptz not null default now()
);
alter table public.app_admins enable row level security;
revoke all on public.app_admins from anon, authenticated, public;

create or replace function public.admin_assert_access()
returns void language plpgsql security definer set search_path = '' as $$
begin
    if auth.uid() is null or not exists (
        select 1 from public.app_admins a where a.user_id = auth.uid()
    ) then
        raise exception 'Доступ запрещён: этот аккаунт не является администратором.' using errcode = '42501';
    end if;
end;
$$;
revoke all on function public.admin_assert_access() from public, anon, authenticated;

create or replace function public.admin_list_accounts()
returns table(user_id uuid, email text, registered_at timestamptz,
              first_name text, last_name text, project_count bigint)
language plpgsql security definer set search_path = '' as $$
begin
    perform public.admin_assert_access();
    return query
        select u.id, u.email::text, u.created_at,
               coalesce(p.first_name, ''), coalesce(p.last_name, ''), count(pr.id)::bigint
        from auth.users u
        left join public.user_profiles p on p.user_id = u.id
        left join public.user_projects pr on pr.owner_id = u.id
        group by u.id, u.email, u.created_at, p.first_name, p.last_name
        order by u.created_at desc;
end;
$$;

create or replace function public.admin_list_projects()
returns table(project_id uuid, owner_id uuid, email text, name text,
              script jsonb, updated_at timestamptz)
language plpgsql security definer set search_path = '' as $$
begin
    perform public.admin_assert_access();
    return query
        select p.id, p.owner_id, u.email::text, p.name, p.script, p.updated_at
        from public.user_projects p
        left join auth.users u on u.id = p.owner_id
        order by p.updated_at desc;
end;
$$;

create or replace function public.admin_update_project(p_project_id uuid, p_name text, p_script jsonb)
returns void language plpgsql security definer set search_path = '' as $$
begin
    perform public.admin_assert_access();
    if char_length(trim(p_name)) not between 1 and 160 or jsonb_typeof(p_script) <> 'array' then
        raise exception 'Некорректные данные сценария.' using errcode = '22023';
    end if;
    update public.user_projects set name = trim(p_name), script = p_script, updated_at = now()
      where id = p_project_id;
    if not found then raise exception 'Сценарий не найден.' using errcode = 'P0002'; end if;
end;
$$;

create or replace function public.admin_delete_project(p_project_id uuid)
returns void language plpgsql security definer set search_path = '' as $$
begin
    perform public.admin_assert_access();
    delete from public.user_projects where id = p_project_id;
    if not found then raise exception 'Сценарий не найден.' using errcode = 'P0002'; end if;
end;
$$;

create or replace function public.admin_update_profile(p_user_id uuid, p_first_name text, p_last_name text)
returns void language plpgsql security definer set search_path = '' as $$
begin
    perform public.admin_assert_access();
    insert into public.user_profiles(user_id, first_name, last_name)
    values (p_user_id, left(trim(coalesce(p_first_name, '')), 80), left(trim(coalesce(p_last_name, '')), 80))
    on conflict (user_id) do update
      set first_name = excluded.first_name, last_name = excluded.last_name, updated_at = now();
end;
$$;

revoke all on function public.admin_list_accounts() from public, anon;
revoke all on function public.admin_list_projects() from public, anon;
revoke all on function public.admin_update_project(uuid, text, jsonb) from public, anon;
revoke all on function public.admin_delete_project(uuid) from public, anon;
revoke all on function public.admin_update_profile(uuid, text, text) from public, anon;
grant execute on function public.admin_list_accounts() to authenticated;
grant execute on function public.admin_list_projects() to authenticated;
grant execute on function public.admin_update_project(uuid, text, jsonb) to authenticated;
grant execute on function public.admin_delete_project(uuid) to authenticated;
grant execute on function public.admin_update_profile(uuid, text, text) to authenticated;

-- After creating your account in the app, replace the email below and run:
-- insert into public.app_admins(user_id)
-- select id from auth.users where lower(email) = lower('admin@example.com')
-- on conflict (user_id) do nothing;
