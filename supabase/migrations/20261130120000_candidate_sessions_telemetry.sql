-- =============================================================================
-- Candidate session lifecycle, structured UA telemetry, and integrity hardening
-- =============================================================================
-- Idempotent: every statement is guarded (IF [NOT] EXISTS / pg_constraint
-- lookups / DROP ... IF EXISTS before CREATE), so re-running is a no-op.
-- Rollback: supabase/rollbacks/20261130120000_candidate_sessions_telemetry.down.sql
--
-- New CHECKs on pre-existing tables are added NOT VALID (enforced for new
-- writes immediately) and then validated in a guarded block: if legacy rows
-- violate one, a NOTICE reports it instead of failing the push. See
-- docs/DB_AUDIT_2026-11.md for the violator queries.
-- =============================================================================

-- Helper: add a CHECK constraint NOT VALID if absent, then try to validate it.
create or replace function private.mq_add_check(
    p_table regclass, p_name text, p_expr text
) returns void
language plpgsql
set search_path = ''
as $$
begin
    if not exists (
        select 1 from pg_constraint where conname = p_name and conrelid = p_table
    ) then
        execute format('alter table %s add constraint %I check (%s) not valid',
                       p_table, p_name, p_expr);
    end if;
    begin
        execute format('alter table %s validate constraint %I', p_table, p_name);
    exception when check_violation then
        raise notice 'constraint %.% left NOT VALID: existing rows violate it', p_table, p_name;
    end;
end;
$$;

revoke all on function private.mq_add_check(regclass, text, text) from public;

-- -----------------------------------------------------------------------------
-- 1. candidate_sessions: one row per portal login
-- -----------------------------------------------------------------------------
create table if not exists public.candidate_sessions (
    id               uuid primary key default gen_random_uuid(),
    corporate_id     uuid not null references public.corporates(id) on delete cascade,
    candidate_id     uuid not null references public.candidates(id) on delete cascade,
    logged_in_at     timestamptz not null default now(),
    last_seen_at     timestamptz not null default now(),
    expires_at       timestamptz not null,
    logged_out_at    timestamptz,
    session_status   text not null default 'ACTIVE',
    logout_reason    text,
    device_id        varchar(64),
    ip_hash          text,
    user_agent       text,
    ua_source        text,
    device_type      text,
    os_name          varchar(64),
    os_version       varchar(64),
    browser_name     varchar(64),
    browser_version  varchar(64),
    created_at       timestamptz not null default now()
);

comment on table public.candidate_sessions is
    'One row per candidate portal login. Timestamps are DB-clock UTC. '
    'ACTIVE until LOGGED_OUT / EXPIRED / ABANDONED / SUPERSEDED / REVOKED.';
comment on column public.candidate_sessions.user_agent is
    'Raw User-Agent (<=1024 chars) kept for forensics; query the parsed columns instead.';
comment on column public.candidate_sessions.logged_out_at is
    'Server time the session ended. For ABANDONED this is last_seen_at, for EXPIRED it is expires_at.';

select private.mq_add_check('public.candidate_sessions', 'candidate_sessions_status_check',
    $c$session_status in ('ACTIVE','LOGGED_OUT','EXPIRED','ABANDONED','SUPERSEDED','REVOKED')$c$);
select private.mq_add_check('public.candidate_sessions', 'candidate_sessions_logout_reason_check',
    $c$logout_reason is null or logout_reason in ('USER_LOGOUT','TOKEN_EXPIRED','INACTIVITY','NEW_LOGIN','ADMIN_RESET')$c$);
select private.mq_add_check('public.candidate_sessions', 'candidate_sessions_lifecycle_check',
    $c$(session_status = 'ACTIVE') = (logged_out_at is null)
       and (logout_reason is null or session_status <> 'ACTIVE')$c$);
select private.mq_add_check('public.candidate_sessions', 'candidate_sessions_time_order_check',
    $c$last_seen_at >= logged_in_at
       and expires_at > logged_in_at
       and (logged_out_at is null or logged_out_at >= logged_in_at)$c$);
select private.mq_add_check('public.candidate_sessions', 'candidate_sessions_user_agent_len_check',
    $c$user_agent is null or char_length(user_agent) <= 1024$c$);
select private.mq_add_check('public.candidate_sessions', 'candidate_sessions_ua_source_check',
    $c$ua_source is null or ua_source in ('header','client_hint')$c$);
select private.mq_add_check('public.candidate_sessions', 'candidate_sessions_device_type_check',
    $c$device_type is null or device_type in ('desktop','mobile','tablet','bot','other')$c$);

create index if not exists candidate_sessions_candidate_login_idx
    on public.candidate_sessions (candidate_id, logged_in_at desc);
create index if not exists candidate_sessions_corporate_login_idx
    on public.candidate_sessions (corporate_id, logged_in_at desc);
-- At most one live session per candidate (single-device lock, enforced in DB).
create unique index if not exists uq_candidate_sessions_one_active
    on public.candidate_sessions (candidate_id) where session_status = 'ACTIVE';
-- Sweeper scans only live sessions.
create index if not exists candidate_sessions_active_last_seen_idx
    on public.candidate_sessions (last_seen_at) where session_status = 'ACTIVE';
create index if not exists candidate_sessions_active_expires_idx
    on public.candidate_sessions (expires_at) where session_status = 'ACTIVE';

alter table public.candidate_sessions enable row level security;
grant select on public.candidate_sessions to authenticated;
revoke insert, update, delete on public.candidate_sessions from authenticated;
grant all on public.candidate_sessions to service_role;

drop policy if exists "candidate_sessions_select_own_or_ops" on public.candidate_sessions;
create policy "candidate_sessions_select_own_or_ops" on public.candidate_sessions
    for select to authenticated
    using (
        (select private.user_is_ops())
        or corporate_id = (select private.user_corporate_id())
    );

-- -----------------------------------------------------------------------------
-- 2. candidate_session_logs: new events, session link, parsed UA, RLS fix
-- -----------------------------------------------------------------------------
alter table public.candidate_session_logs
    add column if not exists session_id      uuid,
    add column if not exists device_type     text,
    add column if not exists os_name         varchar(64),
    add column if not exists os_version      varchar(64),
    add column if not exists browser_name    varchar(64),
    add column if not exists browser_version varchar(64);

do $$
begin
    if not exists (
        select 1 from pg_constraint
        where conname = 'candidate_session_logs_session_id_fkey'
          and conrelid = 'public.candidate_session_logs'::regclass
    ) then
        alter table public.candidate_session_logs
            add constraint candidate_session_logs_session_id_fkey
            foreign key (session_id) references public.candidate_sessions(id) on delete set null;
    end if;
end $$;

-- Replace the event_type whitelist (original inline CHECK was auto-named).
alter table public.candidate_session_logs
    drop constraint if exists candidate_session_logs_event_type_check;
alter table public.candidate_session_logs
    add constraint candidate_session_logs_event_type_check
    check (event_type in (
        'LOGIN', 'LOGOUT', 'SESSION_END', 'CONCURRENT_LOGIN_BLOCKED',
        'MODULE_START', 'MODULE_COMPLETE', 'MODULE_TIMEOUT'
    ));

select private.mq_add_check('public.candidate_session_logs', 'candidate_session_logs_duration_nonneg_check',
    $c$duration_seconds is null or duration_seconds >= 0$c$);
select private.mq_add_check('public.candidate_session_logs', 'candidate_session_logs_device_type_check',
    $c$device_type is null or device_type in ('desktop','mobile','tablet','bot','other')$c$);

create index if not exists candidate_session_logs_session_id_idx
    on public.candidate_session_logs (session_id) where session_id is not null;
create index if not exists candidate_session_logs_corporate_occurred_idx
    on public.candidate_session_logs (corporate_id, occurred_at desc);

drop policy if exists "candidate_session_logs_select_own" on public.candidate_session_logs;
drop policy if exists "candidate_session_logs_select_own_or_ops" on public.candidate_session_logs;
create policy "candidate_session_logs_select_own_or_ops" on public.candidate_session_logs
    for select to authenticated
    using (
        (select private.user_is_ops())
        or corporate_id = (select private.user_corporate_id())
    );
revoke insert, update, delete on public.candidate_session_logs from authenticated;

-- -----------------------------------------------------------------------------
-- 3. candidates: profile field hardening + updated_at
-- -----------------------------------------------------------------------------
-- Safe: active uniqueness is already on (package_id, lower(email)).
update public.candidates
   set email = lower(btrim(email))
 where email <> lower(btrim(email));

select private.mq_add_check('public.candidates', 'candidates_email_lower_check',
    $c$email = lower(email)$c$);
select private.mq_add_check('public.candidates', 'candidates_email_format_check',
    $c$char_length(email) between 3 and 320 and email ~ '^[^[:space:]@]+@[^[:space:]@]+\.[^[:space:]@]+$'$c$);
select private.mq_add_check('public.candidates', 'candidates_full_name_len_check',
    $c$char_length(btrim(full_name)) between 1 and 255$c$);
select private.mq_add_check('public.candidates', 'candidates_access_code_len_check',
    $c$char_length(access_code) between 1 and 36$c$);
select private.mq_add_check('public.candidates', 'candidates_synthesis_attempt_nonneg_check',
    $c$synthesis_attempt_count >= 0$c$);

alter table public.candidates
    add column if not exists updated_at timestamptz not null default now();

drop trigger if exists candidates_set_updated_at on public.candidates;
create trigger candidates_set_updated_at
    before update on public.candidates
    for each row execute function public.set_updated_at();

drop trigger if exists candidate_reports_set_updated_at on public.candidate_reports;
create trigger candidate_reports_set_updated_at
    before update on public.candidate_reports
    for each row execute function public.set_updated_at();

-- -----------------------------------------------------------------------------
-- 4. candidate_progress: status / timestamp consistency
-- -----------------------------------------------------------------------------
select private.mq_add_check('public.candidate_progress', 'candidate_progress_completed_after_start_check',
    $c$completed_at is null or started_at is null or completed_at >= started_at$c$);
select private.mq_add_check('public.candidate_progress', 'candidate_progress_completed_has_time_check',
    $c$status <> 'COMPLETED' or completed_at is not null$c$);
select private.mq_add_check('public.candidate_progress', 'candidate_progress_started_has_time_check',
    $c$status = 'NOT_STARTED' or started_at is not null$c$);
select private.mq_add_check('public.candidate_progress', 'candidate_progress_expires_after_start_check',
    $c$expires_at is null or started_at is null or expires_at >= started_at$c$);
select private.mq_add_check('public.candidate_progress', 'candidate_progress_client_duration_nonneg_check',
    $c$client_duration_seconds is null or client_duration_seconds >= 0$c$);
select private.mq_add_check('public.candidate_progress', 'candidate_progress_server_duration_nonneg_check',
    $c$server_duration_seconds is null or server_duration_seconds >= 0$c$);

-- -----------------------------------------------------------------------------
-- 5. Backfill one historical session per candidate that has logged in
-- -----------------------------------------------------------------------------
insert into public.candidate_sessions (
    corporate_id, candidate_id, logged_in_at, last_seen_at, expires_at,
    logged_out_at, session_status, logout_reason, device_id
)
select
    c.corporate_id,
    c.id,
    c.logged_in_at,
    greatest(c.logged_in_at, coalesce(c.session_last_seen_at, c.logged_in_at)),
    c.logged_in_at + interval '240 minutes',
    case when live.is_live then null
         else greatest(c.logged_in_at, coalesce(c.session_last_seen_at, c.logged_in_at)) end,
    case when live.is_live then 'ACTIVE' else 'ABANDONED' end,
    case when live.is_live then null else 'INACTIVITY' end,
    c.active_device_id
from public.candidates c
cross join lateral (
    select (
        c.active_device_id is not null
        and c.session_last_seen_at > now() - interval '3 minutes'
        and c.logged_in_at + interval '240 minutes' > now()
    ) as is_live
) live
where c.logged_in_at is not null
  and c.deleted_at is null
  and not exists (
      select 1 from public.candidate_sessions s where s.candidate_id = c.id
  );

-- -----------------------------------------------------------------------------
-- 6. Invariant: no naive timestamps in the public schema
-- -----------------------------------------------------------------------------
do $$
declare
    offenders text;
begin
    select string_agg(format('%I.%I', table_name, column_name), ', ')
      into offenders
      from information_schema.columns
     where table_schema = 'public'
       and data_type = 'timestamp without time zone';
    if offenders is not null then
        raise exception 'timestamp without time zone columns found in public: %', offenders;
    end if;
end $$;
