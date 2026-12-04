# **MindQ Production Readiness & Release Checklist**

**Release Scope:** QA (`qa.app.mindqtalent.com`) → Production (`app.mindqtalent.com`)  
**Architecture Stack:** React (Vite \+ TypeScript) • FastAPI • Supabase PostgreSQL (RLS) • Redis \+ ARQ Workers • AWS SES (ap-southeast-2) • Google Gemini • Cloudflare

| Release Metadata | Details |
| :---- | :---- |
| **Target Release Tag** | `v1.0.0-prod` |
| **Environment Nodes** | `prod-node-1 & prod-node-2` |
| **Release Owner** | `[TBD]` |
| **Rollback Owner** | `[TBD]` |
| **Go/No-Go Timestamp (UTC / Asia/Colombo)** | `[TBD]` |
| **Overall Gate Status** | `[ ] Pending Verification` / `[ ] Ready for Production` |

# **1\. Database Schema & Migration Parity (Zero Schema Drift)**

- [ ] **Schema Diff Verification:** Compare all SQLAlchemy models in `backend/app/models/` against the production Supabase PostgreSQL schema (`candidates.synthesis_attempt_count`, `terms_accepted_at`, `active_device_id`, `deleted_at`, `candidate_reports`, `package_modules`) to ensure zero `UndefinedColumnError` (`42703`) or missing relation (`42P01`) errors.  
- [ ] **Supabase Connection Pooling Mode:** Confirm FastAPI connects via Supabase's Session-mode pooler (or direct connection with bounded `pool_size` and `max_overflow`) compatible with `asyncpg` prepared statements.  
- [ ] **Critical Query Indexes:** Verify B-tree/composite indexes exist on high-traffic foreign keys (`corporate_id`, `package_id`, `candidate_id`, `assessment_id`, and `lower(email)`).  
- [ ] **Database Backups & Recovery:** Confirm automated daily backups (and Point-in-Time Recovery if enterprise client SLAs require it) are enabled in Supabase before opening live traffic.

# **2\. Multi-Tenant Isolation & Supabase RLS Lockdown**

- [ ] **RLS Enabled Across All Public Tables:** Verify Row-Level Security is active on every table (`corporates`, `hr_users`, `packages`, `assessments`, `candidates`, `candidate_progress`, `candidate_responses`, `candidate_reports`) and Supabase Security Advisor reports zero exposed tables.  
- [ ] **Strict `anon` & `authenticated` Grants:** Confirm the `anon` role has zero `SELECT`, `INSERT`, `UPDATE`, or `DELETE` privileges on sensitive tables, and `authenticated` access is strictly scoped by `auth.uid()` (`hr_users` company and ops/admin policies).  
- [ ] **API-Level Tenant Scoping (BOLA Prevention):** Audit every FastAPI `/api/v1/client/*`, `/api/v1/packages/*`, and `/api/v1/notifications/*` endpoint to verify `corporate_id` ownership is enforced from the authenticated session rather than trusted from request parameters.  
- [ ] **Secrets & API Docs Hardening:** Confirm `SUPABASE_SERVICE_ROLE_KEY`, `GEMINI_API_KEY`, AWS SES credentials, and JWT signing secrets exist exclusively in backend server environment variables (never in Vite build bundles), and disable `/docs` and `/redoc` (`docs_url=None`, `redoc_url=None`) in production.

# **3\. Assessment Runner Integrity & Concurrency**

- [ ] **Server-Authoritative Timer & Row Locking:** Verify `POST /start`, `POST /autosave`, and `POST /submit` enforce server-side UTC timestamps, `FOR UPDATE` row locking on `candidate_progress`, and database `CHECK` constraints preventing answer edits once `status = 'COMPLETED'`.  
- [ ] **Candidate OTP & Single-Session Controls:** Test candidate OTP login (`/api/v1/candidates/auth/otp/send` and `/verify`), single active session enforcement (`active_device_id`), tab-switch/integrity telemetry, and question shuffling end-to-end.  
- [ ] **Automated Expiry Sweep Cron:** Confirm `mindq-worker.service` executes `cron:task_sweep_expired_assessments` every 30 seconds across worker nodes so abandoned or expired assessments close automatically; verify the 1-minute post-deadline sweep finalizes expired package attempts, queuing partial-completion reports and PDF pre-renders for candidates with \>= 1 finished module; and confirm `candidate_session_logs` records UTC timestamps and parsed user-agent telemetry cleanly.

# **4\. Async Workers, Email Deliverability & AI Guardrails**

- [ ] **Multi-Node Code & Worker Parity:** Verify both Node 1 (`172.26.7.203`) and Node 2 (`172.26.25.34`) run the exact same Git commit across `mindq.service` and `mindq-worker.service`, connected to the shared Redis instance (`arq:queue` draining cleanly with zero stuck jobs).  
- [ ] **AWS SES Production Access:** Confirm AWS SES (`ap-southeast-2`) is out of Sandbox mode so candidate invites and HR completion notifications deliver to any external corporate or personal domain.  
- [ ] **Cloudflare Email Authentication DNS:** Verify **DKIM** (3 `CNAME` records), **SPF** (`v=spf1 include:amazonses.com ~all`), and **DMARC** (`_dmarc` TXT record) are published in Cloudflare DNS for `mindqtalent.com` so emails land in Primary inboxes rather than Spam.  
- [ ] **AI Synthesis Caps & Prompt Guardrails:** Verify Gemini API timeouts, the 3-attempt synthesis cap (`synthesis_attempt_count`), prompt-fencing against candidate prompt injection, and banned-language review holds (`BannedLanguageError`) fail gracefully without blocking deterministic scores.

# **5\. Edge Routing, Load Balancer & Cloudflare WAF**

- [ ] **CORS & Trusted Hosts Lockdown:** Restrict FastAPI `CORSMiddleware` and `TrustedHostMiddleware` strictly to `https://app.mindqtalent.com` (removing localhost and QA origins from production environment config).  
- [ ] **Cloudflare WAF & Bot Challenge Rules:** Confirm global Bot Fight Mode does not challenge authenticated `/api/v1/*` browser `POST` requests (or configure a Custom WAF Skip rule for authenticated API traffic with an `Authorization` header), while keeping strict rate limits on anonymous `/otp/send`, login, and bulk invite endpoints.  
- [ ] **Load Balancer Health & Git Release Tag:** Confirm `/health` checks pass across both backend nodes and tag the release commit (`git tag v1.0.0-prod`) for rapid rollback if needed.

# **6\. End-to-End Golden-Path Smoke Test (Final Dry Run)**

- [ ] **Step 1 — Company & HR Onboarding:** Ops admin creates a test company (`@app.mindqtalent.com`), invites an HR user, and confirms HR logs into `/client/dashboard` with proper tenant isolation.  
- [ ] **Step 2 — Suite Creation & Candidate Invite:** HR publishes a multi-module assessment suite and invites a fresh external candidate email; verify invite email arrives in Primary inbox within 30 seconds with valid PIN and link.  
- [ ] **Step 3 — Candidate Exam & Autosave Flow:** Candidate verifies OTP, completes all modules (including testing timer persistence across refresh and post-submit answer lock), and submits cleanly.  
- [ ] **Step 4 — Scoring, Synthesis & PDF Report:** Verify background worker completes deterministic scoring and Gemini synthesis, HR views the executive report in the portal, downloads the client-isolated PDF, and receives the "Report ready" email.  
- [ ] **Step 5 — Expired Deadline & Partial Completion Check:** Verify that an expired package with partial completion (X / Y modules, X \>= 1\) displays `"Incomplete - X / Y assessments completed"` in HR and Admin portals, generates a downloadable partial report with unstarted modules marked "Not started", and keeps 0 / Y candidates without a report.

# **7\. Observability, Alerting & Error Tracking**

- [ ] **Centralized & Structured Logging:** Confirm `mindq.service` and `mindq-worker.service` logs (including `otp_send_timing`, Gemini synthesis failures, and ARQ task errors) are centralized and searchable across both `prod-node-1` and `prod-node-2`.  
- [ ] **Error Tracking & Real-Time Alerts:** Verify error tracking captures unhandled FastAPI 500s, React error boundaries, and failed ARQ jobs, with real-time alerts routed for 5xx spikes, Redis drops, or AWS SES bounce/complaint spikes.  
- [ ] **Redis & ARQ Queue Health:** Monitor `arq:queue` depth, worker heartbeats, and Redis `maxmemory-policy` set to `noeviction` so queued background jobs are never evicted under memory pressure.

# **8\. Load, Rate-Limit & Failure-Mode Resilience**

- [ ] **Concurrent Exam Burst & Deadline Load Test:** Simulate a realistic candidate cohort starting modules, triggering `/autosave` simultaneously, and hitting `close_time` concurrently to confirm DB connection pool stability and ARQ worker throughput.  
- [ ] **Graceful External Dependency Degradation:** Confirm deterministic scores still save and synthesize with bounded retries if Google Gemini times out or rate-limits, and background OTP/invite delivery handles AWS SES throttling without blocking HTTP requests.

# **9\. Rollback Plan & Blast-Radius Control**

- [ ] **Pre-Agreed Rollback Triggers:** Define explicit thresholds (e.g., 5xx error rate above 1% for 5 minutes, OTP delivery outage, or exam submission failure) that trigger an immediate rollback without debate.  
- [ ] **Backward-Compatible Migrations & Backend Rollback:** Verify all applied Supabase migrations are backward-compatible with the prior release commit, and document exact commands to revert `prod-node-1` and `prod-node-2` to the previous Git tag and restart `mindq.service` and `mindq-worker.service`.  
- [ ] **Frontend & CDN Cache Rollback:** Document Cloudflare Pages rollback steps and verify `Cache-Control` headers (`no-store` on `index.html`, immutable hashed assets) prevent stale clients from hitting rolled-back APIs.

