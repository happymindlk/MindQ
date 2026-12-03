# Candidate session logs: timestamps and telemetry

## Time zones

- **Storage:** every timestamp on `candidate_sessions` and `candidate_session_logs` is `timestamptz`. Postgres stores it as an absolute instant; the 20261130120000 migration fails if any `timestamp without time zone` column exists in `public`.
- **Writers:** session lifecycle times (`logged_in_at`, `last_seen_at`, `expires_at`, `logged_out_at`, sweep `SESSION_END`) come from DB `now()`. Log `occurred_at` is copied from those DB values for LOGIN, LOGOUT, MODULE_START (`progress.started_at`), MODULE_COMPLETE, and MODULE_TIMEOUT (`progress.completed_at`). Only CONCURRENT_LOGIN_BLOCKED falls back to the app clock, `datetime.now(timezone.utc)`. `record_session_event` converts any `occurred_at` to UTC: naive values are treated as UTC, and aware non-UTC values are converted rather than relabelled.
- **API:** asyncpg returns aware UTC datetimes, and Pydantic serialises them as ISO-8601 with `Z`. Clients must convert to local time and must not strip the suffix.
- **Display in Sri Lanka (Asia/Colombo, UTC+05:30, no DST):** the Supabase table editor and SQL editor show `timestamptz` in the session zone, which is UTC. Convert only when reading:

```sql
select event_type,
       occurred_at,                                        -- UTC, e.g. 2026-12-02 04:30:00+00
       occurred_at at time zone 'Asia/Colombo' as occurred_at_lk,  -- 2026-12-02 10:00:00
       session_id, device_type, os_name, os_version, browser_name
  from public.candidate_session_logs
 where candidate_id = :candidate_id
 order by occurred_at;

-- Or for the whole SQL editor session:
set timezone = 'Asia/Colombo';   -- timestamptz now prints as ...+05:30
```

`x at time zone 'Asia/Colombo'` returns a *naive* local timestamp. Use it for display only, and never write it back into a `timestamptz` column, because Postgres would then read it as UTC and shift it by 5h30m.

## Column population per event

| Event | `session_id` | `ip_hash` / `device_id` | Parsed UA columns |
|---|---|---|---|
| LOGIN | new session | request | request |
| CONCURRENT_LOGIN_BLOCKED | the blocking ACTIVE session | requesting device | requesting device |
| LOGOUT | token `sid` | request | request |
| MODULE_START / MODULE_COMPLETE | verified token `sid` (`request.state`) | request | request |
| MODULE_TIMEOUT (worker) | portal session covering `started_at` | copied from that session | copied from that session (raw UA into `browser`) |
| SESSION_END (sweeper SQL) | the ended session | copied from that session | copied from that session (raw UA into `browser`) |

Parsed UA columns come from `User-Agent`, falling back to `X-Browser-Info`. Gaps are filled from `Sec-CH-UA`, `-Mobile` and `-Platform`, which Chromium sends on every HTTPS request. When `Sec-CH-UA-Platform-Version` is present, it replaces the frozen Chromium OS version: `Windows NT 10.0` is reported for both Windows 10 and 11. Missing or malformed headers produce NULLs and never raise. Some NULLs are expected and are not a defect:

- Rows from tokens minted before sessions existed (no `sid`) have no `session_id`.
- Safari and Firefox send no client hints, so their columns come from the UA only.
- `device_type = 'other'` means the UA was present but could not be classified.

## Legacy rows (written before 20261130120000)

These rows have NULL `session_id` and NULL parsed columns. The raw UA is in `browser`. Older SESSION_END and MODULE_TIMEOUT rows have an empty `browser`; their raw UA can only come from the linked `candidate_sessions.user_agent`. Sessions created by the migration's one-per-candidate backfill have no UA at all, so rows linked to them (or to no session) have no source and stay NULL until the candidate signs in again.

1. **Link `session_id`** by attaching each row to the latest session that began at or before it and had not ended:

```sql
update public.candidate_session_logs l
   set session_id = (
        select cs.id
          from public.candidate_sessions cs
         where cs.candidate_id = l.candidate_id
           and cs.logged_in_at <= l.occurred_at
           and l.occurred_at <= coalesce(cs.logged_out_at, cs.expires_at)
         order by cs.logged_in_at desc
         limit 1)
 where l.session_id is null;
```

   The migration backfilled only one historical session per candidate (their last login), so older events stay unlinked. That is correct, because no session row exists for them.

2. **Parse UA columns** from `browser`, falling back to the linked session's `user_agent` (which is also copied into an empty `browser`). Run step 1 first so more rows have a session link. Existing values are never overwritten. Start with a dry run, then apply:

```
cd backend
python -m scripts.backfill_session_log_ua
python -m scripts.backfill_session_log_ua --apply
```

3. **Check coverage:**

```sql
select event_type,
       count(*)                                   as rows,
       count(*) filter (where session_id is null) as no_session,
       count(*) filter (where device_type is null) as no_device_type,
       count(*) filter (where ip_hash is null)    as no_ip_hash
  from public.candidate_session_logs
 group by event_type
 order by event_type;
```
