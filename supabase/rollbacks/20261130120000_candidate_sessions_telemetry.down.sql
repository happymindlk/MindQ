-- Rollback for migrations/20261130120000_candidate_sessions_telemetry.sql
-- NOT applied by `supabase db push` (lives outside migrations/). Run manually:
--   psql "$DATABASE_URL" -f supabase/rollbacks/20261130120000_candidate_sessions_telemetry.down.sql
-- then delete the version row:
--   delete from supabase_migrations.schema_migrations where version = '20261130120000';
-- Idempotent. DESTRUCTIVE: drops candidate_sessions and the new log columns.

-- 4. candidate_progress
alter table public.candidate_progress
    drop constraint if exists candidate_progress_completed_after_start_check,
    drop constraint if exists candidate_progress_completed_has_time_check,
    drop constraint if exists candidate_progress_started_has_time_check,
    drop constraint if exists candidate_progress_expires_after_start_check,
    drop constraint if exists candidate_progress_client_duration_nonneg_check,
    drop constraint if exists candidate_progress_server_duration_nonneg_check;

-- 3. candidates / candidate_reports
drop trigger if exists candidate_reports_set_updated_at on public.candidate_reports;
drop trigger if exists candidates_set_updated_at on public.candidates;
alter table public.candidates
    drop column if exists updated_at,
    drop constraint if exists candidates_email_lower_check,
    drop constraint if exists candidates_email_format_check,
    drop constraint if exists candidates_full_name_len_check,
    drop constraint if exists candidates_access_code_len_check,
    drop constraint if exists candidates_synthesis_attempt_nonneg_check;
-- (Lower-casing of candidates.email is not reverted; it is lossless for lookups.)

-- 2. candidate_session_logs
drop policy if exists "candidate_session_logs_select_own_or_ops" on public.candidate_session_logs;
drop policy if exists "candidate_session_logs_select_own" on public.candidate_session_logs;
create policy "candidate_session_logs_select_own" on public.candidate_session_logs
    for select to authenticated
    using (corporate_id = private.user_corporate_id());

delete from public.candidate_session_logs
 where event_type in ('LOGOUT', 'SESSION_END', 'CONCURRENT_LOGIN_BLOCKED');
alter table public.candidate_session_logs
    drop constraint if exists candidate_session_logs_event_type_check;
alter table public.candidate_session_logs
    add constraint candidate_session_logs_event_type_check
    check (event_type in ('LOGIN', 'MODULE_START', 'MODULE_COMPLETE', 'MODULE_TIMEOUT'));

drop index if exists public.candidate_session_logs_session_id_idx;
drop index if exists public.candidate_session_logs_corporate_occurred_idx;
alter table public.candidate_session_logs
    drop constraint if exists candidate_session_logs_session_id_fkey,
    drop constraint if exists candidate_session_logs_duration_nonneg_check,
    drop constraint if exists candidate_session_logs_device_type_check,
    drop column if exists session_id,
    drop column if exists device_type,
    drop column if exists os_name,
    drop column if exists os_version,
    drop column if exists browser_name,
    drop column if exists browser_version;

-- 1. candidate_sessions
drop table if exists public.candidate_sessions;

drop function if exists private.mq_add_check(regclass, text, text);
