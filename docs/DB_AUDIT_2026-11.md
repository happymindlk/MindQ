# MindQ database audit: candidates, sessions, assessments, audit trail

**Date:** 2026-11-30
**Scope:**
- `supabase/migrations/*` (47 files, up to `20261127131000`)
- `backend/app` models, services and endpoints
- the candidate portal in `frontend/src`

**Remediation migration:** `supabase/migrations/20261130120000_candidate_sessions_telemetry.sql`
**Rollback:** `supabase/rollbacks/20261130120000_candidate_sessions_telemetry.down.sql`

Each finding is tagged **Fixed** (handled in this change) or **Open** (recommended, not done here).

## What was already in good shape

These items need no change:
- **Timezone-aware timestamps.** Every timestamp column in `public` is `timestamptz`. None is `timestamp without time zone` and no dates are stored as text. The new migration now fails if a naive timestamp column is ever added.
- **Server-side times.** The server records every login, start, autosave, submit and timeout time. It uses Postgres `now()` or a timezone-aware UTC clock in the app. Client-supplied durations (`client_duration_seconds`, `elapsed_seconds`) are stored only as advisory values and never trusted.
- **Indexes on foreign keys.** Every foreign key on the audited tables has a leading index.

---

## Critical

| # | Finding | Status |
|---|---|---|
| C1 | **No session lifecycle.**<br>• `candidates.logged_in_at` is overwritten on every login.<br>• Logout only sets `active_device_id = NULL`: no time, no reason, no audit row.<br>• A logout, an idle timeout and a closed tab all look the same.<br>• Login history is lost. | **Fixed.** New `candidate_sessions` table, one row per login, with `logged_in_at`, `last_seen_at`, `expires_at`, `logged_out_at`, `session_status` and `logout_reason`. All values come from the DB clock. |
| C2 | **Logout does not revoke the token.** A candidate JWT stayed valid for its full 240-minute TTL after logout, and a token copied to another device kept working. | **Fixed.**<br>• Tokens carry a `sid` claim.<br>• Each request checks that the session is still `ACTIVE` and that the `X-Device-Id` matches the bound device. If either check fails the request gets `401 "Session ended"`.<br>• Older tokens without `sid` still work until they expire. |

## High

| # | Finding | Status |
|---|---|---|
| H1 | **Single-device lock was soft and lived only in app code.** A second device was blocked for only 3 minutes after the last request, even mid-assessment. Blocked attempts were not recorded. | **Fixed.**<br>• Rule R1: another device is refused with a 409 while a module is `IN_PROGRESS` and unexpired, or while the session was seen in the last 3 minutes.<br>• The refusal is logged as `CONCURRENT_LOGIN_BLOCKED`, with the requesting device's parsed user agent and `ip_hash`.<br>• The same check runs at OTP send, so no code is emailed that would then fail.<br>• HR reset revokes every session (`REVOKED`/`ADMIN_RESET`).<br>• The database enforces one `ACTIVE` session per candidate through a partial unique index. |
| H2 | **User agent was client-controlled and unparsed.**<br>• Only `X-Browser-Info` (`navigator.userAgent`, set by the page) was stored, as raw text.<br>• The real `User-Agent` header was never read.<br>• Reports could not group by browser or OS. | **Fixed.**<br>• `app/services/user_agent.py` uses `ua-parser` to fill `device_type`, `os_name`, `os_version`, `browser_name` and `browser_version` on sessions and log rows.<br>• It reads the transport header first and falls back to `X-Browser-Info`.<br>• The raw string is kept, capped at 1024 characters, for forensics. |
| H3 | **The `candidate_session_logs.event_type` CHECK could not represent logout or other session events.** | **Fixed.** The CHECK now also allows `LOGOUT`, `SESSION_END` and `CONCURRENT_LOGIN_BLOCKED`. A `session_id` foreign key was added. |
| H4 | **`candidate_session_logs` RLS policy was inconsistent with other tables.**<br>• No ops branch.<br>• Not wrapped in `(select …)`, so it is re-evaluated for every row. | **Fixed.** Recreated as `candidate_session_logs_select_own_or_ops`. Writes revoked from `authenticated`. |
| H5 | **`candidate_progress` allowed impossible states:**<br>• `COMPLETED` without `completed_at`<br>• `IN_PROGRESS` without `started_at`<br>• `completed_at` earlier than `started_at`<br>• the `>= 0` duration CHECKs were missing on databases where `20261030120000` re-added the columns | **Fixed.** Five CHECKs added NOT VALID, then validated where existing data allows (see "Validating legacy rows" below). |
| H6 | **N+1 query in `POST /admin/jobs/nudge-due`.** It ran one candidate query and one progress query per package. | **Fixed.** Now one query for all candidates and one for all progress. |

## Medium

| # | Finding | Status |
|---|---|---|
| M1 | **`candidates` field constraints were loose.**<br>• No `updated_at`.<br>• No length or format CHECK on `email`, `full_name` or `access_code`.<br>• The database did not enforce lower-case email; only the service did. | **Fixed.**<br>• Emails backfilled to `lower(btrim())`.<br>• CHECKs added: lower-case, 3–320 characters, basic `x@y.z` shape; `full_name` 1–255; `access_code` 1–36; `synthesis_attempt_count >= 0`.<br>• `updated_at` added with a trigger.<br>• Pydantic now lower-cases email.<br>• The verify request rejects unknown fields.<br>• The login form email has `maxLength=320`. |
| M2 | **`candidate_reports.updated_at` had no trigger.** | **Fixed.** `set_updated_at` trigger attached. |
| M3 | **The session audit trail is deleted with its candidate.** `candidate_session_logs` and `candidate_sessions` cascade on candidate delete. | **Open, intentional.** GDPR erasure (`erase_candidate`) depends on this cascade. If the trail must survive soft-delete, it already does, because soft-delete only sets `deleted_at`. |
| M4 | **`ip_hash` is an unsalted SHA-256.** The IPv4 space is small enough to brute-force. | **Open.** Switch to an HMAC keyed with a server secret. Existing hashes would stop matching, so plan the change. |
| M5 | **Unbounded reads.**<br>• `GET /admin/candidates` (`candidate_overview` view) reads every tenant with no pagination.<br>• `select * from package_overview` has no limit.<br>• `client_package.list_client_pipeline` loads every candidate for a corporate. | **Open.** Add keyset pagination. |
| M6 | **`created_at` and `occurred_at` are stamped by the app clock, not the DB clock.** Applies to `candidates.created_at` and `candidate_session_logs.occurred_at`. Both are still aware UTC. | **Partly fixed.** All session rows use DB `now()`. LOGIN, LOGOUT and SESSION_END log rows take their time from the session row. Other `_utcnow()` defaults are unchanged. |

## Low

| # | Finding | Status |
|---|---|---|
| L1 | **Duplicate columns:** `assessments.time_limit_minutes` vs `duration_seconds`, and `support_tickets.details` vs `description`. | **Open.** |
| L2 | **No enum CHECKs** on `support_tickets.status` and `issue_category`. | **Open.** |
| L3 | **Some migrations cannot be re-run.** `20261118120000` creates its policy without `drop policy if exists`, and several early migrations use plain `create table` / `create trigger`. | **Open.** New migrations follow the guarded pattern. |
| L4 | **Likely real personal data in the repo.** `local_dump.sql` (repo root) and `supabase/snippets/*.sql` probably contain real PII. | **Open.** Remove them from the repo and purge them from git history. |
| L5 | **`_utcnow()` is copy-pasted** across about 10 modules. | **Open.** Cosmetic. |
| L6 | **`candidate_login_challenges` has no link to `candidates`.** | **Open, by design.** A challenge exists before the candidate row does. |

---

## Session lifecycle reference

| `session_status` | `logout_reason` | `logged_out_at` | Trigger |
|---|---|---|---|
| `ACTIVE` | — | NULL | Successful OTP verify |
| `LOGGED_OUT` | `USER_LOGOUT` | DB `now()` | `POST /candidate/logout` |
| `SUPERSEDED` | `NEW_LOGIN` | DB `now()` | New login allowed by R1: same device, or the old session is stale and no module is in progress |
| `REVOKED` | `ADMIN_RESET` | DB `now()` | HR/admin `POST /admin/candidates/{id}/reset` |
| `EXPIRED` | `TOKEN_EXPIRED` | `expires_at` | Sweeper: `expires_at < now()` (TTL is 240 minutes, from `CANDIDATE_TOKEN_TTL_MINUTES`) |
| `ABANDONED` | `INACTIVITY` | `last_seen_at` | Sweeper: `last_seen_at < now() - 90 min` |

**Heartbeat.** `last_seen_at` is updated by any authenticated candidate request, including autosave. It is throttled to one write per 60 seconds and always uses the DB clock.

**Sweeper.** `task_sweep_stale_sessions` runs every 5 minutes in the ARQ worker. It closes sessions and writes a matching `SESSION_END` log row in the same statement. Expiry is checked first.

**Why `logged_out_at` is accurate for ungraceful exits.** A closed tab, a crash or lost network leaves no logout request. The sweeper therefore records the exit time as the last time the server actually heard from the candidate (`last_seen_at`), not the time the sweeper ran.

**Reading the device columns.** Every modern browser starts its user agent with `Mozilla/5.0`. This is a compatibility leftover from Netscape and says nothing about the actual browser. Query `browser_name`, `os_name` and `device_type` instead of matching on the raw `user_agent`.

New read endpoint: `GET /api/v1/admin/candidates/{id}/sessions`, scoped to the caller's tenant; ops can read any tenant.

## Validating legacy rows

New CHECKs on existing tables are added `NOT VALID`, then validated. If old rows violate a CHECK, the migration prints a NOTICE and keeps going: new writes are still checked, and the old rows are left alone. To find constraints that were left unvalidated:

```sql
select conrelid::regclass, conname
from pg_constraint
where not convalidated and conname like any (array['candidate%', 'candidates%']);
```

Example query for violating rows:

```sql
select id, status, started_at, completed_at
from public.candidate_progress
where (status = 'COMPLETED' and completed_at is null)
   or (status <> 'NOT_STARTED' and started_at is null)
   or completed_at < started_at;
```

After fixing the data, validate the constraint:

```sql
alter table public.candidate_progress validate constraint candidate_progress_completed_has_time_check;
```
