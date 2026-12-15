# **MindQ Production Readiness & Release Checklist**

**Release Scope:** QA (`qa.app.mindqtalent.com`) → Production (`app.mindqtalent.com`, API `api.mindqtalent.com`)  
**Architecture Stack:** React (Vite \+ TypeScript) • FastAPI • Supabase PostgreSQL (RLS) • Redis \+ ARQ Workers • AWS SES (ap-southeast-2) • Google Gemini • Cloudflare

| Release Metadata | Details |
| :---- | :---- |
| **Target Release Tag** | `v1.0.0-prod` (not yet tagged) |
| **Environment Nodes** | `prod-node-1` (`172.26.7.203`) & `prod-node-2` (`172.26.25.34`, `ip-172-26-25-34`) |
| **Supabase Project** | `nakxfofxwncsvddkkgfy` |
| **Services** | `mindq-prod.service` (Uvicorn on `127.0.0.1:8001`) & `mindq-prod-worker.service` (ARQ) |
| **Release Owner** | `[TBD]` |
| **Rollback Owner** | `[TBD]` |
| **Go/No-Go Timestamp (UTC / Asia/Colombo)** | `[TBD]` |
| **Overall Gate Status** | `[x] Pending Verification` / `[ ] Ready for Production` |

**Status key:** ✅ Done / verified · 🟡 Partial: code verified or one part done, runtime check still needed · ⚠️ At risk · ❓ Not verified · ❌ Not started

**Last reviewed:** 2026-12-10

**Done in production so far:**
- `.env` on node 2 is wired to Supabase `nakxfofxwncsvddkkgfy`, through the pooler on `aws-1-ap-southeast-2.pooler.supabase.com`.
- `db_pool_warmup_failed` is fixed.
- The login hook (`custom_access_token_hook`) grants are in place.
- Admin login works, and OTP email arrives through SES.
- `SUPABASE_LOGO_BUCKET` is set to `company-logos`.
- `mindq-prod` and `mindq-prod-worker` are active on node 2.

**Code hardening:** Section 5 (CORS, trusted hosts, docs gate) is merged to `main` (#204).

# **1\. Database Schema & Migration Parity (Zero Schema Drift)**

- [ ] **Schema Diff Verification:** Compare all SQLAlchemy models in `backend/app/models/` against the production Supabase PostgreSQL schema (`candidates.synthesis_attempt_count`, `terms_accepted_at`, `active_device_id`, `deleted_at`, `candidate_reports`, `package_modules`) to ensure zero `UndefinedColumnError` (`42703`) or missing relation (`42P01`) errors.  
  - **Status:** ⚠️ At risk. The login-hook grants had to be applied by hand, but migrations `20260823151159` and `20261127131000` already contain them. This suggests not all 49 migrations reached production.
  - **To close:**
    - Run `select count(*), max(version) from supabase_migrations.schema_migrations;` and expect 49, ending in `20261204120000`.
    - Or run `supabase link --project-ref nakxfofxwncsvddkkgfy && supabase migration list` and compare local with remote.
    - Check that the listed columns and tables exist.
- [ ] **Supabase Connection Pooling Mode:** Confirm FastAPI connects via Supabase's Session-mode pooler (or direct connection with bounded `pool_size` and `max_overflow`) compatible with `asyncpg` prepared statements.  
  - **Status:** 🟡 Partial. Production uses the pooler, and the code works with transaction mode (`statement_cache_size=0` and unique statement names, `backend/app/database.py:94-96`).
  - **To close:** Confirm the pooler port (6543 is transaction mode, 5432 is session mode). Check that the `db_engine_configured` log line shows bounded `pool_size` / `max_overflow` on both nodes.
- [ ] **Critical Query Indexes:** Verify B-tree/composite indexes exist on high-traffic foreign keys (`corporate_id`, `package_id`, `candidate_id`, `assessment_id`, and `lower(email)`).  
  - **Status:** ❓ Not verified. The indexes are defined in migrations, so this depends on migration parity.
  - **To close:** Confirm migration parity, or spot-check with `select indexname from pg_indexes where schemaname='public';`.
- [ ] **Database Backups & Recovery:** Confirm automated daily backups (and Point-in-Time Recovery if enterprise client SLAs require it) are enabled in Supabase before opening live traffic.  
  - **Status:** ❌ Not started.
  - **To close:** Open Supabase Dashboard → Database → Backups. Point-in-time recovery is a paid add-on; turn it on only if a client SLA requires it.

# **2\. Multi-Tenant Isolation & Supabase RLS Lockdown**

- [ ] **RLS Enabled Across All Public Tables:** Verify Row-Level Security is active on every table (`corporates`, `hr_users`, `packages`, `assessments`, `candidates`, `candidate_progress`, `candidate_responses`, `candidate_reports`) and Supabase Security Advisor reports zero exposed tables.  
  - **Status:** ❓ Not verified.
  - **To close:**
    - This query should return 0 rows: `select c.relname from pg_class c join pg_namespace n on n.oid=c.relnamespace where n.nspname='public' and c.relkind='r' and not c.relrowsecurity;`
    - Security Advisor should show zero errors.
- [ ] **Strict `anon` & `authenticated` Grants:** Confirm the `anon` role has zero `SELECT`, `INSERT`, `UPDATE`, or `DELETE` privileges on sensitive tables, and `authenticated` access is strictly scoped by `auth.uid()` (`hr_users` company and ops/admin policies).  
  - **Status:** 🟡 Partial. The `supabase_auth_admin` grants for the login hook are done.
  - **To close:**
    - Check what `anon` can access: `select table_name, privilege_type from information_schema.role_table_grants where grantee='anon' and table_schema='public';`
    - Confirm the new `hr_users` read policy applies only to `supabase_auth_admin`: `select policyname, roles, cmd from pg_policies where tablename='hr_users';`
- [x] **API-Level Tenant Scoping (BOLA Prevention):** Audit every FastAPI `/api/v1/client/*`, `/api/v1/packages/*`, and notifications endpoint (mounted at `/api/v1/admin/candidates/*`) to verify `corporate_id` ownership is enforced from the authenticated session rather than trusted from request parameters.  
  - **Status:** ✅ Code-verified in the 2026-12-04 audit.
  - **Evidence:**
    - Client routes scope every query to the token's `corporate_id`, and another company's candidate returns 404.
    - Package routes are for ops users only, and ops access across companies is intended.
    - Notification routes check the candidate's `corporate_id` against the caller's.
  - **Minor follow-up:** notification routes return 403 rather than 404 for another company's candidate, so a caller can tell the candidate exists.
- [ ] **Secrets & API Docs Hardening:** Confirm `SUPABASE_SERVICE_ROLE_KEY`, `GEMINI_API_KEY`, AWS SES credentials, and JWT signing secrets exist exclusively in backend server environment variables (never in Vite build bundles), and disable `/docs` and `/redoc` in production.  
  - **Status:** 🟡 Code done. The frontend contains no server secrets. Docs are served only when `DEBUG` is on and the environment is not production (`api_docs_urls()` in `backend/app/main.py`).
  - **To close:**
    - The production `.env` has `ENVIRONMENT=production` and `DEBUG=false`.
    - `curl -s -o /dev/null -w '%{http_code}' https://api.mindqtalent.com/docs` returns `404`.

# **3\. Assessment Runner Integrity & Concurrency**

- [ ] **Server-Authoritative Timer & Row Locking:** Verify `POST /start`, `POST /autosave`, and `POST /submit` enforce server-side UTC timestamps, `FOR UPDATE` row locking on `candidate_progress`, and a database trigger (`candidate_responses_lock_completed`) preventing answer edits once `status = 'COMPLETED'`.  
  - **Status:** 🟡 Code-verified. All three endpoints lock the progress row and use the database clock. The answer lock is a trigger: a CHECK constraint can't look at another table.
  - **To close:**
    - The trigger exists in production: `select tgname from pg_trigger where tgname='candidate_responses_lock_completed';`
    - Then run smoke-test step 3.
- [ ] **Candidate OTP & Single-Session Controls:** Test candidate OTP login (`/api/v1/candidates/auth/otp/send` and `/verify`), single active session enforcement (`active_device_id`), tab-switch/integrity telemetry, and question shuffling end-to-end.  
  - **Status:** 🟡 Partial. Admin OTP works in production; candidate OTP hasn't been tested yet.
  - **To close:**
    - Run smoke-test step 3.
    - Log in as the same candidate on a second device; the first session should end.
- [ ] **Automated Expiry Sweep Cron:**
  - Confirm `mindq-prod-worker.service` runs `task_sweep_expired_assessments` every 30 seconds, so abandoned or expired assessments close automatically.
  - Confirm the 1-minute post-deadline sweep (`task_sweep_closed_packages`) finalizes expired package attempts and queues partial-completion reports and PDF pre-renders for candidates with \>= 1 finished module.
  - Confirm `candidate_session_logs` records UTC timestamps and parsed user-agent telemetry cleanly.
  - **Status:** 🟢 Mostly done. Both jobs are registered (`backend/app/jobs/worker.py:67,69`), the worker is active on node 2, and session logs store UTC times and parsed OS and browser fields.
  - **To close:** Check that the sweeps appear in the logs: `journalctl -u mindq-prod-worker --since '10 min ago' | grep -E 'sweep|cron'`.

# **4\. Async Workers, Email Deliverability & AI Guardrails**

- [ ] **Multi-Node Code & Worker Parity:** Verify both Node 1 (`172.26.7.203`) and Node 2 (`172.26.25.34`) run the exact same Git commit across `mindq-prod.service` and `mindq-prod-worker.service`, connected to the shared Redis instance (`arq:queue` draining cleanly with zero stuck jobs).  
  - **Status:** ❌ Only node 2 (`ip-172-26-25-34`) has been verified.
  - **To close:**
    - On both nodes, `git -C /home/ubuntu/mindq-prod rev-parse --short HEAD` prints the same commit.
    - On both nodes, `systemctl is-active mindq-prod mindq-prod-worker` reports both active.
    - `redis-cli -u "$REDIS_URL" ZCARD arq:queue` stays near 0.
- [ ] **AWS SES Production Access:** Confirm AWS SES (`ap-southeast-2`) is out of Sandbox mode so candidate invites and HR completion notifications deliver to any external corporate or personal domain.  
  - **Status:** 🟡 Not proven. Admin OTP delivery also works in sandbox mode when the recipient address is verified.
  - **To close:** `aws sesv2 get-account --region ap-southeast-2 --query ProductionAccessEnabled` returns `true`.
- [ ] **Cloudflare Email Authentication DNS:** Verify **DKIM** (3 `CNAME` records), **SPF** (`v=spf1 include:amazonses.com ~all`), and **DMARC** (`_dmarc` TXT record) are published in Cloudflare DNS for `mindqtalent.com` so emails land in Primary inboxes rather than Spam.  
  - **Status:** ❓ Not verified.
  - **To close:**
    - `aws sesv2 get-email-identity --email-identity mindqtalent.com --region ap-southeast-2 --query DkimAttributes.Status` returns `SUCCESS`.
    - `dig +short TXT mindqtalent.com` shows the SPF record.
    - `dig +short TXT _dmarc.mindqtalent.com` shows the DMARC record.
- [ ] **AI Synthesis Caps & Prompt Guardrails:** Verify Gemini API timeouts, the 5-attempt synthesis cap (`synthesis_attempt_count`, refunded when no completion came back; ops reset via `POST /admin/candidates/{id}/synthesis/reset`), prompt-fencing against candidate prompt injection, and banned-language review holds (`BannedLanguageError`) fail gracefully without blocking deterministic scores.  
  - **Status:** 🟡 Code-verified.
    - 30-second Gemini timeout.
    - The 3-attempt cap is enforced in one atomic database update.
    - Candidate text is wrapped in per-request tagged blocks so it can't act as instructions.
    - Banned-language results are held for review.
    - Scoring is a separate job from Gemini synthesis.
  - **To close:** Smoke-test step 4 confirms the production `GEMINI_API_KEY` works.

# **5\. Edge Routing, Load Balancer & Cloudflare WAF**

- [ ] **CORS & Trusted Hosts Lockdown:** Restrict FastAPI `CORSMiddleware` to `https://app.mindqtalent.com` and `TrustedHostMiddleware` to `api.mindqtalent.com` (removing localhost and QA origins from production environment config).  
  - **Status:** 🟡 Code done in #204.
    - In production, CORS accepts only the exact origins configured.
    - The QA, `*.mindq.pages.dev` and other subdomain origins are rejected.
    - The Host check runs when `ALLOWED_HOSTS` is set, and `/health*` is exempt.
  - **To close:**
    1. The production `.env` has `CORS_ORIGINS=https://app.mindqtalent.com` and `FRONTEND_URL=https://app.mindqtalent.com`. If `FRONTEND_URL` is blank, email links fall back to `mindq.pages.dev`.
    2. nginx contains `proxy_set_header Host $host;`.
    3. Add `ALLOWED_HOSTS=api.mindqtalent.com` and restart.
    4. A request with `Host: evil.example` gets 400.
    5. An `OPTIONS` request from `Origin: https://qa.app.mindqtalent.com` gets no `Access-Control-Allow-Origin` header.
- [ ] **Client IP Behind Proxy (rate limits):** Uvicorn listens on `127.0.0.1:8001` behind nginx and Cloudflare. Unless the API knows to trust the proxy's forwarded client IP, every user shares one per-IP rate-limit bucket.  
  - **Status:** ❓ Not verified.
  - **To close:** Set `TRUSTED_PROXY_HOPS=1` (or 2 if both Cloudflare and nginx are in front) and `CLIENT_IP_HEADER=CF-Connecting-IP` in the production `.env` on both nodes.
- [ ] **Cloudflare WAF & Bot Challenge Rules:** Confirm global Bot Fight Mode does not challenge authenticated `/api/v1/*` browser `POST` requests (or configure a Custom WAF Skip rule for authenticated API traffic with an `Authorization` header), while keeping strict rate limits on anonymous `/otp/send`, login, and bulk invite endpoints.  
  - **Status:** ❌ Not started.
  - **To close:**
    - Add a skip rule for `api.mindqtalent.com/api/v1/*` requests that carry an `Authorization` header.
    - Add rate-limit rules on `/api/v1/candidates/auth/otp/send`, `/api/v1/admin/auth/login`, `/api/v1/hr/auth/*` and `/api/candidates/invite`.
- [ ] **Load Balancer Health & Git Release Tag:** Confirm `/health/ready` checks pass across both backend nodes. `/health/ready` checks the database and Redis; `/health` only reports that the process is up. Tag the release commit (`git tag v1.0.0-prod`) for rapid rollback if needed.  
  - **Status:** 🟡 Partial. The endpoint exists.
  - **To close:**
    - Point the load balancer probe at `/health/ready`.
    - `curl https://api.mindqtalent.com/health/ready` returns `"database":"ok","redis":"ok"`.
    - Tag the exact commit production is running (from the parity check): `git tag -a v1.0.0-prod <sha> -m "MindQ v1.0.0 production" && git push origin v1.0.0-prod`.

# **6\. End-to-End Golden-Path Smoke Test (Final Dry Run)**

Run this last, with a fresh external Gmail or Outlook address, so it also tests SES production access and DMARC. **Status:** 🟡 Started; admin login and OTP are verified.

- [ ] **Step 1 — Company & HR Onboarding:** Ops admin creates a test company (`@app.mindqtalent.com`), invites an HR user, and confirms HR logs into `/client/dashboard` with proper tenant isolation.  
- [ ] **Step 2 — Suite Creation & Candidate Invite:** HR publishes a multi-module assessment suite and invites a fresh external candidate email; verify invite email arrives in Primary inbox within 30 seconds with valid PIN and link.  
- [ ] **Step 3 — Candidate Exam & Autosave Flow:** Candidate verifies OTP, completes all modules (including testing timer persistence across refresh and post-submit answer lock), and submits cleanly.  
- [ ] **Step 4 — Scoring, Synthesis & PDF Report:** Verify background worker completes deterministic scoring and Gemini synthesis, HR views the executive report in the portal, downloads the client-isolated PDF, and receives the "Report ready" email. Also confirm report PDFs are cached in a **private** bucket (`R2_REPORTS_BUCKET_NAME`), never in the public `company-logos` bucket.  
- [ ] **Step 5 — Expired Deadline & Partial Completion Check:** Verify that an expired package with partial completion (X / Y modules, X \>= 1\) displays `"Incomplete - X / Y assessments completed"` in HR and Admin portals, generates a downloadable partial report with unstarted modules marked "Not started", and keeps 0 / Y candidates without a report.

# **7\. Observability, Alerting & Error Tracking**

- [ ] **Centralized & Structured Logging:** Confirm `mindq-prod.service` and `mindq-prod-worker.service` logs (including `otp_send_timing`, Gemini synthesis failures, and ARQ task errors) are centralized and searchable across both `prod-node-1` and `prod-node-2`.  
  - **Status:** ❌ Not started.
- [ ] **Error Tracking & Real-Time Alerts:** Verify error tracking captures unhandled FastAPI 500s, React error boundaries, and failed ARQ jobs, with real-time alerts routed for 5xx spikes, Redis drops, or AWS SES bounce/complaint spikes.  
  - **Status:** ❌ Not started.
  - **To close:**
    - Set `SENTRY_DSN` on both nodes and restart.
    - Send a test event with an ops token: `curl -H "Authorization: Bearer <ops JWT>" https://api.mindqtalent.com/api/v1/debug/sentry-trigger`. Confirm the alert fires.
    - Add CloudWatch or SNS alerts for SES bounces and complaints.
- [ ] **Redis & ARQ Queue Health:** Monitor `arq:queue` depth, worker heartbeats, and Redis `maxmemory-policy` set to `noeviction` so queued background jobs are never evicted under memory pressure.  
  - **Status:** ❓ Not verified.
  - **To close:** `redis-cli -u "$REDIS_URL" CONFIG GET maxmemory-policy` returns `noeviction`. Also set it in `redis.conf` so it survives a restart.

# **8\. Load, Rate-Limit & Failure-Mode Resilience**

- [ ] **Concurrent Exam Burst & Deadline Load Test:** Simulate a realistic candidate cohort starting modules, triggering `/autosave` simultaneously, and hitting `close_time` concurrently to confirm DB connection pool stability and ARQ worker throughput.  
  - **Status:** ❌ Not started. A short k6 or Locust script can log in N candidates and fire autosave at the same moment.
- [ ] **Graceful External Dependency Degradation:** Confirm deterministic scores still save and synthesize with bounded retries if Google Gemini times out or rate-limits, and background OTP/invite delivery handles AWS SES throttling without blocking HTTP requests.  
  - **Status:** 🟡 Code-verified: synthesis failures don't stop scores from saving.
  - **To close:** On a QA box with a bad `GEMINI_API_KEY`, confirm scores still save and the report shows synthesis as failed.

# **9\. Rollback Plan & Blast-Radius Control**

- [ ] **Pre-Agreed Rollback Triggers:** Define explicit thresholds (e.g., 5xx error rate above 1% for 5 minutes, OTP delivery outage, or exam submission failure) that trigger an immediate rollback without debate.  
  - **Status:** ❌ Not started.
- [ ] **Backward-Compatible Migrations & Backend Rollback:** Verify all applied Supabase migrations are backward-compatible with the prior release commit, and document exact commands to revert `prod-node-1` and `prod-node-2` to the previous Git tag and restart `mindq-prod.service` and `mindq-prod-worker.service`.  
  - **Status:** ❌ Not started.
  - **Runbook draft:** On each node, run `git -C /home/ubuntu/mindq-prod checkout <previous-tag>`, then `sudo systemctl restart mindq-prod mindq-prod-worker`, then confirm `/health/ready` returns 200.
- [ ] **Frontend & CDN Cache Rollback:** Document Cloudflare Pages rollback steps and verify `Cache-Control` headers (`no-store` on `index.html`, immutable hashed assets) prevent stale clients from hitting rolled-back APIs.  
  - **Status:** ❌ Not started.
