# MindQ Candidate Report — Current Structure (Snapshot)

> Snapshot of the candidate report as implemented on branch
> `fix/reliable-report-synthesis-and-report-polish` (HEAD `0b637f8`, 2026-12-15).
> Describes existing behaviour only; nothing here is a proposal.
> File paths are relative to the repo root.

---

## 0. End-to-end flow at a glance

```
Candidate finishes modules
        │
        ▼
build_module_outcomes()  ──►  deterministic scores, bands, subscales, status
        │                       (backend/app/services/report_synthesis.py)
        ▼
refresh_report_synthesis (ARQ job)  ──►  Gemini ReportNarrative (v5 prompt)
        │                       (backend/app/services/background.py, jd_scoring.py)
        ▼
assemble_technical_report_data()  ──►  MindQReportResponse (JSON)
        │                       (backend/app/api/v1/candidate_reports.py)
        ├──► candidate_reports snapshot row (cached payload)
        ├──► prewarm_report_pdf (ARQ) ──► WeasyPrint PDF cached in storage
        ▼
GET …/report-data  ──►  useReportData() (polls while generating)
        ▼
<MindQReport data=… />  (on-screen preview + browser print)

GET …/report       ──►  serve_report_pdf() ──► WeasyPrint report.html ──► PDF download
GET …/reports-zip  ──►  same PDF path per candidate ──► ZIP
```

Two renderers produce the same layout:

| Surface | Renderer | Source |
|---|---|---|
| On-screen preview (client + admin) and browser print | React | `frontend/src/features/mindq-report/mindq-report.jsx` |
| Downloaded PDF (single + bulk ZIP) | Jinja2 + WeasyPrint (server) | `backend/app/templates/report.html` + `backend/app/services/report_view.py` |

`report_view.py` is a Python port of the React `toViewModel()` so the two stay in step.

---

## 1. Top-level report data fields & statuses

### 1.1 Endpoints

| Method & path | Portal | Handler | Response |
|---|---|---|---|
| `GET /api/v1/client/candidates/{candidate_id}/report-data` | Client (HR) | `client_report_data` — `backend/app/api/v1/client.py` | `MindQReportResponse` |
| `GET /api/v1/candidates/{candidate_id}/report-data` | Admin / ops (HR context) | `get_candidate_report_data` — `backend/app/api/v1/candidate_reports.py` | `MindQReportResponse` |
| `GET /api/v1/client/candidates/{candidate_id}/report` | Client | `client_report_pdf` — `client.py` | PDF (or HTML fallback) attachment |
| `GET /api/v1/admin/candidates/{id}/report` | Admin / ops | `generate_candidate_report` — `backend/app/api/v1/reports.py` | PDF (or HTML fallback) attachment |
| `GET /api/v1/client/packages/{package_id}/reports-zip?offset=` | Client | `client_package_reports_zip` — `client.py` | `application/zip`, ≤100 reports per part |
| `POST /api/v1/client/candidates/{candidate_id}/report/retry` | Client | `client_report_retry` — `client.py` | `ReportRetryResponse` |
| `POST /api/v1/candidates/{candidate_id}/report/retry` | Admin / ops | `retry_candidate_report` — `candidate_reports.py` | `ReportRetryResponse` |

All report-data and PDF routes go through `build_technical_report_data()`. It serves the `candidate_reports` snapshot when one is valid, and otherwise assembles the report live. Every access is audit-logged (`log_report_accessed`, `format="json"` or `"pdf"`). Each route is rate-limited (`report_view_limiter`, `report_limiter` or `reports_zip_limiter`).

### 1.2 `MindQReportResponse` schema

Defined in `backend/app/schemas/mindq_report.py` (`MindQReport` → `MindQReportResponse`).

#### Identity / header

| Field | Type | Source | Rendered? |
|---|---|---|---|
| `candidate_id` | UUID | candidate row | No (routing only) |
| `candidate_full_name` | str | candidate | **Yes**: H1 title, page title |
| `candidate_email` | str | candidate | **Yes**: meta grid |
| `target_role` | str | `package.target_role` or `package.title` | **Yes**: meta grid, page header description |
| `company_name` | str | corporate | **Yes**: header (client name) |
| `company_logo_url` | str \| null | corporate (https only, localhost filtered) | **Yes**: header logo, with a monogram fallback |
| `completed_at` | datetime \| null | latest finalized module (only when scores are released) | No |
| `total_assessments_completed` | int | count of released breakdown rows (or finalized modules while withheld) | **Yes**: "Assessments completed" |
| `total_assessments` | int | modules in the package | **Yes**: shown as "X / Y" only when the report is partial |

#### Status / readiness flags

| Field | Type | Meaning |
|---|---|---|
| `synthesis_status` | `ok` \| `failed` \| `skipped` \| `pending` \| `generating` \| `held_for_review` | State of the AI narrative (see 1.3) |
| `report_status` (computed) | `generating` \| `ready` \| `failed` | Client-facing readiness derived from `synthesis_status` |
| `scores_withheld` | bool | Before the deadline with modules unfinished: every score is masked |
| `incomplete` | bool | Deadline passed with some modules never finalized; finalized modules are released |
| `snapshot_schema` | int | Currently `2` (`REPORT_SNAPSHOT_SCHEMA`); older snapshots are rebuilt live |

#### AI narrative (from Gemini `ReportNarrative`; empty unless synthesis exists **and** scores are released)

| Field | Type / limits (from `ReportNarrative`) | Rendered in UI/PDF? |
|---|---|---|
| `executive_summary` | str | **Yes**: Executive Summary card |
| `strengths` | list[str], 3–6 | **Yes**: Strengths column |
| `areas_to_explore` | list[str], 3–6 (legacy alias `risks_and_antipatterns` is also read) | **Yes**: Areas to explore column |
| `category_summaries` | list[{category: Cognitive\|Personality\|Behavioral, summary}] | **Yes**: paragraph under each category heading |
| `headline` | str | **No** (returned only) |
| `key_takeaways` | list[str], exactly 3 | **No** |
| `role_alignment` | list[`RoleAlignmentReportItem`] | **No** |
| `work_environment_notes` | list[str], 2–4 | **No** |
| `interview_focus_areas` | list[str], 3–5 | **No** |
| `verify_separately` | list[str] | **No** |
| `support_suggestions` | list[str], ≤3 | **No** |
| `reliability_notes` | list[str] | **No** |

`category_summaries` always has an entry for each psychometric pillar the candidate completed. If Gemini prose is missing, `fallback_category_summary()` supplies a deterministic two-sentence summary.

#### Scores

| Field | Type | Notes |
|---|---|---|
| `category_averages` | dict \| null | **Always null.** Scoring Spec v2 forbids averaging unlike tests. The React dashboard cards (`vm.scoreCards`) are hard-coded to `[]`. |
| `competency_breakdown` | list[`AssessmentBreakdownItem`] | One row per package module, sorted by category order then assessment position |
| `custom_questions` | list[`ReportCustomQuestion`] | Technical items, with answer keys stripped; empty while scores are withheld |

#### `AssessmentBreakdownItem` (one competency row)

| Field | Notes | Rendered? |
|---|---|---|
| `category` | `Cognitive` \| `Personality` \| `Behavioral` \| `Technical` | Group heading |
| `assessment_name` | module title | **Yes** |
| `score` | 0–100 or null | **Yes**: bar + `%` |
| `display_score` | preformatted value (e.g. trait / count instruments, `Incomplete`) | **Yes**: overrides `%` text |
| `band` | band label; `"Timed Out / Incomplete"` when timed out | **Yes**: appended as `· band` |
| `score_kind` | e.g. `traits`, `circumplex`, `count`, `domain` | No (affects which rows exist) |
| `subscales[]` | `{name, mean, sum, position_pct, band, band_label}` | **Yes**: nested facet rows (see `visibleSubscales`) |
| `performance_summary` | one sentence (Gemini or deterministic fallback) | **Yes** |
| `role_relevance` | one sentence from Gemini | **No** |
| `subscale_notes[]` | `{subscale_key, note}` from Gemini | **No** |
| `status` | `COMPLETED` \| `TIMED_OUT` \| `IN_PROGRESS` \| `NOT_STARTED` \| … | Drives badges |
| `scores_released` | bool | `false` → status-only row |
| `timed_out` | bool | Timed-out badge + status note |
| `status_note` | Timed-out explanation, or `"Not started"` | **Yes** (timed-out note) |

#### `ReportCustomQuestion` (Granular Technical Assessment)

`id`, `prompt`, `question_type`, `score`, `response_summary` (the candidate's answer), `evaluated_competency`, `ai_evaluation`, `ai_eval_status` (`ok` \| `failed`, legacy `unavailable`), `scorecard[]`.

#### `RoleAlignmentReportItem` (returned, not rendered)

`capability_key`, `capability_label`, `importance`, `alignment`, `alignment_label` (from `ALIGNMENT_LABELS`), `confidence`, `evidence`. (`ALIGNMENT_LABEL_NOTE` exists in `report-copy.js` but nothing uses it yet.)

### 1.3 Status model

**`synthesis_status` → `report_status`** (`report_status_from_synthesis`):

| `synthesis_status` | `report_status` | When it happens (`_resolve_synthesis_status`) | Frontend behaviour |
|---|---|---|---|
| `ok` | `ready` | Fresh cached narrative | Full report |
| `skipped` | `ready` | No target role / nothing to synthesise | Scores + "needs a target role" fallback |
| `held_for_review` | `ready` | Narrative held by the safety review | Treated as ready |
| `generating` | `generating` | Narrative missing, stale or failed, retry budget left; a run is in flight or was just queued (self-healing) | Skeletons + polling every 2.5 s |
| `pending` | `generating` | Scores withheld, or a PDF warmer saw a missing/stale cache without queueing | **No polling** (`isPayloadGenerating` checks `synthesis_status === 'generating'`) |
| `failed` | `failed` | Lifetime cap of **5** synthesis attempts reached (`MAX_CANDIDATE_SYNTHESIS_ATTEMPTS`, `backend/app/synthesis_limits.py`) | Scores only; narrative sections show fallbacks; `narrativeStatus = 'unavailable'` |

**Score release rules** (`assemble_technical_report_data`):

- Before the package deadline, release is all-or-nothing. If any module is unfinished, `scores_withheld=true` and every breakdown row is status-only, with no narrative and no custom questions.
- After the deadline, every finalized module (time-up included) is released, `incomplete=true`, and never-started modules show as `NOT_STARTED`.

**Dashboard row readiness** (separate from the payload): `dashboard_report_state()` in `backend/app/services/report_readiness.py` sets `report_status` on each candidate row in `client_package.py` (also `report_available` and `report_path = /client/candidates/{id}` when ready).

**Frontend readiness helpers** (`frontend/src/features/mindq-report/report-readiness.js`):

| Helper | Rule |
|---|---|
| `isReportAvailable(c)` | `status ∈ {completed, incomplete}` and `report_available` |
| `reportReadiness(c)` | `null` / `generating` / `ready`; `failed` reads as `ready` (no user-facing failed state) |
| `isPayloadGenerating(p)` | `synthesis_status === 'generating'` (falls back to `report_status`) |
| `isPayloadFailed(p)` | `report_status === 'failed'` or `synthesis_status === 'failed'` |

**`useReportData` narrative status** (`use-report-data.js`): `generating` → `ready` / `delayed` (poll budget of 10 min spent, or 4 consecutive poll failures) / `unavailable` (failed). `narrativeLoading` is true only for `generating`.

### 1.4 Caching layers

| Layer | Where | Key / invalidation |
|---|---|---|
| Report JSON snapshot | `candidate_reports` table (`backend/app/models/candidate_report.py`), read/written by `backend/app/services/report_snapshot.py` | Written only for final states (`ok`/`skipped`/`held_for_review`). Ignored if `snapshot_is_stale()` (old schema, or a score-masked payload). |
| PDF bytes | Supabase storage (`storage_service.fetch_cached_report` / `store_cached_report`) | `report_cache_key()` in `backend/app/services/report_cache.py` hashes `RENDER_VERSION="3"`, the template, the narrative fields and everything else. Not cached while `generating`. |
| Client SWR cache | `frontend/src/lib/query-cache` key `report:{candidateId}` | A cached `generating`/`failed` payload is always refetched |

---

## 2. Section-by-section UI layout & hierarchy

The order below is the order of `MindQReport` in `mindq-report.jsx`; `report.html` uses the same order.

### 2.0 Page chrome (outside the report, `print:hidden`)

Rendered by `frontend/src/pages/client/candidate-report.jsx` and `frontend/src/pages/admin/CandidateReportPreview.jsx`:

- `PageHeader`: title = candidate name (or "Assessment Report"); description = `Assessment Report · {target_role || company_name}`.
- Actions: **← Dashboard** (client) / **← Assessment History** (admin), and **Download PDF** (server PDF, disabled until data loads).
- States:
  - **Loading** (first fetch): `<SkeletonRows rows={8} />`
  - **Error** with nothing rendered yet: `EmptyState` "Report unavailable" + **Try again** (`retry`). A failed refetch never replaces a report already on screen.
  - **Loaded**: an A4 paper sheet (`max-w-[210mm]`, `px-[15mm]`, shadow) wrapping `<MindQReport data narrativeLoading />`.

### 2.1 Report body

```
┌───────────────────────────── mq-first-page (kept on one page) ─────────────────────────────┐
│ [MindQ brand mark]                                          [Client logo | monogram] Name  │
│ ASSESSMENT REPORT  (eyebrow)                                                               │
│ Candidate Full Name  (H1)                                                                  │
│ Target role │ Email │ Assessments completed ("N" or "X / Y" when partial)                  │
│ ── (category dashboard cards: never shown, scoreCards = []) ──                             │
│ ┌ Executive Summary ───────────────────────────────────────────────────────────────────┐   │
│ │ summary text │ 5-line skeleton │ status fallback                                     │   │
│ └──────────────────────────────────────────────────────────────────────────────────────┘   │
│ ┌ Responsible-use statement ───────────────────────────────────────────────────────────┐   │
│ └──────────────────────────────────────────────────────────────────────────────────────┘   │
└────────────────────────────────────────────────────────────────────────────────────────────┘
Competency Breakdown (H2, glued to the first group)
  [Preparing competency insights…]   (on-screen only, while generating)
  ┌ Cognitive (H3) ─ category summary paragraph ─────────────────────────────────┐
  │ Module name  [badge]      ███████░░░░░   72% · Above average                 │
  │    Facet name             █████░░░░░░    55% · Average                       │
  │    performance summary sentence │ 2-line skeleton                            │
  │    status note (timed out)                                                   │
  └──────────────────────────────────────────────────────────────────────────────┘
  ┌ Personality ┐  ┌ Behavioral ┐  ┌ Technical (no category summary) ┐
┌ Strengths ──────────────┐┌ Areas to explore ────────┐   (two columns)
│ • bullet / skeleton     ││ • bullet / skeleton      │
└─────────────────────────┘└──────────────────────────┘
Granular Technical Assessment (H2)       (only if custom_questions is non-empty)
  ┌ Question 1                                   [85%] ┐
  │ Prompt (H3)   [evaluated competency chip]          │
  │ ▌Candidate answer  <pre>…</pre>                    │
  │ Evaluation / Feedback: text + scorecard bullets    │
  └────────────────────────────────────────────────────┘
Footer: [MindQ mark]  confidentiality notice (MindQ (Pvt.) Ltd.) + fit disclaimer (amber)
```

#### 2.1.1 Header (`header.mq-header`)

- `MindQBrandMark` (`mindq-brand-mark.jsx`), size 32.
- Client block: `<img class="mq-logo">` from `safeLogoUrl(logoSrc ?? company_logo_url)` (`report-logo.js`), otherwise a monogram of the company's first letter, plus `company_name`.
- Eyebrow `REPORT_TITLE` = "Assessment Report" (`report-copy.js`).
- H1 = `candidate_full_name` (falls back to "Candidate").
- Meta grid (`dl.mq-meta-grid`, 3 columns): **Target role** (`—` if empty), **Email** (`—`), **Assessments completed**.
  - Partial reports (`incomplete` or `scores_withheld`) show `total_assessments_completed / total_assessments`.
  - Otherwise the count is the number of rendered finished rows, so the header always matches the cards.

#### 2.1.2 Category score dashboard (`section.mq-dashboard`)

Present in the markup but **never rendered**: `toViewModel` returns `scoreCards: []` and the backend sends `category_averages = null`.

#### 2.1.3 Executive Summary (`section.mq-card.summary-box`)

Shows the first case that applies:

1. `executive_summary` text.
2. `narrativeLoading` → `NarrativeSkeleton` (5 lines, `role="status"`).
3. `SynthesisFallback` by state:

| Condition | React copy (`mindq-report.jsx`) |
|---|---|
| `scores_withheld` | "Results are withheld until the candidate finishes every assessment or the package deadline passes." |
| `failed` | "An executive summary is not available for this report. All scores below are complete." |
| `skipped` | "An executive summary needs a target role and at least one completed assessment." |
| `generating` (not loading, e.g. `delayed`) | "Competency insights are still being prepared and are added to this report automatically once ready." |
| other (`pending`) | "The executive summary is not available yet. Scoring may still be in progress; reopen this report shortly." |

#### 2.1.4 Responsible-use card (`section.mq-responsible-use`)

Static `RESPONSIBLE_USE_STATEMENT`: one input among CV, interviews and references; no hiring recommendation, fit score or ranking; candidates needing adjustments should be accommodated.

#### 2.1.5 Competency Breakdown (`section.competency-section`)

- H2 "Competency Breakdown", kept in the same unbreakable block as the **first** category group.
- `PreparingCaption` ("Preparing competency insights…") while `narrativeLoading`.
- Groups (`CategoryBreakdown`, `article.mq-group`) in `CATEGORY_ORDER` = Cognitive → Personality → Behavioral → Technical. Each group has:
  - H3 category name.
  - `p.mq-group-summary` from `category_summaries` (psychometric pillars only; Technical has none).
  - `ul.mq-score-list` of rows (`li.mq-score-item.competency-card`, `data-pdf-row`).
- **Row grid**: name (+ badge) │ `ScoreBar` (only when `score != null`) │ value text (`formatRowValue`: `display_score` or `xx.x%`, then `· band`).
- **Row variants** (from `toBreakdownRows`):

| Variant | Trigger | Rendering |
|---|---|---|
| Normal | released, has a score, display score or subscales | bar + value + subscales + summary |
| Timed out | `timed_out` or `status=TIMED_OUT` | red badge "Timed Out / Incomplete", band forced to "Timed Out / Incomplete", value "Incomplete" with an empty bar if no score, status note "Candidate ran out of time before completing all items. Displayed score reflects attempted responses only." |
| Not started | `status=NOT_STARTED` (after the deadline) | "Not started" badge, no bar, no value |
| Withheld | `scores_released=false` | status chip "Completed" / "In progress" / "Not started" / "Time up", no bar |
| Dropped | released, not timed out, with no score, display score or subscales | not rendered |

- **Subscales** (`ul.mq-subscales`): rows of facet name │ bar (`position_pct`) │ `xx% · band_label`. `visibleSubscales()` (`report-subscales.js`) hides a single facet that repeats the module name (e.g. Personal Initiative, CogniCheck).
- **Per-row narrative**: `performance_summary`. While loading, rows that are not withheld or not started show a 2-line skeleton.
- **Empty state** (no groups): "Competency scores are not available yet.", or a caption + 4-line skeleton while loading.

#### 2.1.6 Strengths / Areas to explore (`section.mq-strengths-risks`, kept together)

- Two columns: **Strengths** (`strengths`) and **Areas to explore** (`areas_to_explore`).
- Each column shows a bulleted list, a 3-line skeleton (while loading), or a fallback: "No strengths recorded yet." / "No areas to explore recorded yet."
- The preparing caption spans both columns while either list is empty and loading.

#### 2.1.7 Granular Technical Assessment (`section.mq-section`, only when `custom_questions.length > 0`)

For each question, an `article.mq-q-card` kept whole:

- "Question N" label and a score badge (`xx%`) when scored.
- H3 prompt (or "Untitled question"), then an `evaluated_competency` chip.
- `blockquote.mq-answer`: "Candidate answer" + `<pre>{response_summary}</pre>` (omitted when empty).
- "Evaluation / Feedback": `ai_evaluation` text + `scorecard` bullets, or "Evaluation pending or unavailable for this item." when it is missing or `ai_eval_status === 'failed'`.

#### 2.1.8 Footer (`footer.mq-footer`, `data-pdf-footer`)

MindQ brand mark plus two lines from `report-copy.js`:

- **Confidentiality notice**: `FOOTER_NOTICE_PREFIX` + "MindQ (Pvt.) Ltd." + `FOOTER_NOTICE_SUFFIX`.
- **Fit disclaimer** (`FIT_DISCLAIMER`, amber, bold): "This assessment is not an indication of whether the candidate is a good fit…"

### 2.2 Loading / empty / partial state summary

| Situation | Header count | Exec summary | Breakdown | Strengths / Areas | Technical Qs |
|---|---|---|---|---|---|
| First load | — | — | — | — | — (page `SkeletonRows`) |
| Scores withheld (`pending`) | `X / Y` | withheld copy | status-only rows with chips | "No … recorded yet." | hidden |
| Generating (polling) | `N` | 5-line skeleton | scores + 2-line skeletons per row, caption | 3-line skeletons | shown (item evals may be pending) |
| Delayed (poll budget spent) | `N` | "still being prepared" copy | scores, fallback summaries if any | "No … recorded yet." | shown |
| Failed (cap reached) | `N` | "not available… scores below are complete" | scores + deterministic fallback summaries | "No … recorded yet." | shown |
| Skipped | `N` | "needs a target role" | scores + fallback summaries | "No … recorded yet." | shown |
| Incomplete after deadline | `X / Y` | narrative of finalized modules | released rows + Not-started / Timed-out rows | narrative | shown |
| Ready (`ok`) | `N` | summary | full | full | shown |

### 2.3 Dashboard entry points (before the report opens)

- **View Report** button per candidate: `frontend/src/pages/client/report-action.jsx`.
  - Purple when `ready`.
  - Muted "Generating…" spinner when `generating`; it unlocks after 90 s (`REPORT_GENERATING_UNLOCK_MS`) and opens the score report.
  - Muted with `REPORT_PENDING_HINT` when the report is not available yet.
- **Download All Reports** (per package): `frontend/src/features/mindq-report/download-all-reports-button.jsx` + `use-bulk-report-download.js`, mounted in `frontend/src/pages/client/package-accordion.jsx`. Counts `isReportReady` candidates.

---

## 3. Component & file map

### 3.1 Backend: assembly

| Concern | File | Key symbols |
|---|---|---|
| HTTP schema | `backend/app/schemas/mindq_report.py` | `MindQReportResponse`, `AssessmentBreakdownItem`, `SubscaleScore`, `CategorySummaryItem`, `RoleAlignmentReportItem`, `ReportCustomQuestion`, `report_status_from_synthesis`, `REPORT_SNAPSHOT_SCHEMA`, `role_alignment_for_report` |
| AI narrative schema | `backend/app/schemas/jd_evaluation.py` | `ReportNarrative`, `CompetencyBreakdownItem`, `CategorySummary`, `RoleAlignmentItem`, `REPORT_NARRATIVE_JSON_SCHEMA`, `ALIGNMENT_LABELS` |
| Admin report-data / retry routes + live assembly | `backend/app/api/v1/candidate_reports.py` | `get_candidate_report_data`, `retry_candidate_report`, `build_technical_report_data`, `assemble_technical_report_data`, `_resolve_synthesis_status`, `_custom_questions`, `_persist_view_snapshot` |
| Client report-data / PDF / ZIP / retry routes | `backend/app/api/v1/client.py` | `client_report_data`, `client_report_pdf`, `client_package_reports_zip`, `client_report_retry` |
| Admin PDF route | `backend/app/api/v1/reports.py` | `generate_candidate_report` |
| Module outcomes, scores, breakdown rows, fallbacks | `backend/app/services/report_synthesis.py` | `ModuleOutcome`, `build_module_outcomes`, `build_competency_breakdown`, `build_category_summaries`, `performance_summaries`, `fallback_performance_summary`, `fallback_category_summary`, `compute_category_averages`, `prompt_assessments`, `TIMED_OUT_*`, `NOT_STARTED_*` |
| Synthesis (Gemini) call + cache | `backend/app/services/jd_scoring.py` | `JdScoringService.read_cached`, `CachedSynthesis`, `synthesis_cap_reached` |
| Prompt text | `backend/app/prompts/jd_scoring.py` (live), `backend/app/prompts/report_synthesis_prompt.txt` (pointer), `docs/MindQ_Report_Prompt_v5.md` | `SYSTEM_INSTRUCTION`, `build_user_prompt` (`PROMPT_VERSION = "mindq-report-v5"`) |
| Attempt cap | `backend/app/synthesis_limits.py` | `MAX_CANDIDATE_SYNTHESIS_ATTEMPTS = 5` |
| Background jobs | `backend/app/services/background.py` | `refresh_report_synthesis`, `prewarm_report_pdf` |
| Readiness, self-heal, run lock, retry | `backend/app/services/report_readiness.py` | `dashboard_report_state`, `heal_report_synthesis`, `claim_synthesis_lock`, `request_report_retry`, `load_dashboard_report_statuses` |
| Dashboard row fields | `backend/app/services/client_package.py` | `report_status`, `report_available`, `report_path` |
| JSON snapshot | `backend/app/models/candidate_report.py`, `backend/app/services/report_snapshot.py` | `CandidateReport`, `read_report_snapshot`, `snapshot_from_row`, `snapshot_is_stale`, `upsert_report_snapshot` |
| DB migrations | `supabase/migrations/20261110140000_candidate_reports_snapshot.sql`, `20261120183000_candidate_synthesis_attempt_cap.sql`, `20261014100000_report_synthesis_remove_fit.sql`, `20260823152455_storage_reports.sql` | — |

### 3.2 Backend: PDF / export rendering

| Concern | File | Key symbols |
|---|---|---|
| PDF delivery, storage cache, headers, filenames | `backend/app/services/report_pdf.py` | `serve_report_pdf`, `render_report`, `render_and_store_report`, `report_filename`, `report_content_disposition` |
| WeasyPrint render + safe URL fetcher | `backend/app/services/report_service.py` | `ReportService.render_report_html`, `ReportService.generate_report_bytes`, `build_safe_url_fetcher` |
| Python view-model (port of React `toViewModel`) | `backend/app/services/report_view.py` | `build_report_view`, `_to_breakdown_rows`, `visible_subscales`, `facet_position_pct`, `format_score` |
| HTML/CSS template | `backend/app/templates/report.html` | Jinja2 template |
| PDF cache key | `backend/app/services/report_cache.py` | `report_cache_key`, `NARRATIVE_FIELDS`, `RENDER_VERSION` |
| Bulk ZIP packaging | `backend/app/services/report_zip.py` | `pack_reports_zip`, `iter_reports_zip`, `ZIP_MAX_REPORTS=100`, `ZIP_RENDER_CONCURRENCY=3` |

### 3.3 Frontend: report rendering (`frontend/src/features/mindq-report/`)

| File | Responsibility |
|---|---|
| `mindq-report.jsx` | **The report layout.** `MindQReport`, `toViewModel`, `toBreakdownRows`, `groupByCategory`, `CategoryBreakdown`, `ScoreBar`, `SynthesisFallback`, `NarrativeSkeleton`, `PreparingCaption` |
| `report-styles.js` | `REPORT_CSS` (embedded styles, incl. `@media print` / `@page` A4), `REPORT_WIDTH_PX` |
| `report-fonts.js` | Poppins `@font-face` CSS (`REPORT_FONT_FACE_CSS`) |
| `report-copy.js` | All static copy: title, category order, footer notice, fit disclaimer, responsible-use statement, `ALIGNMENT_LABEL_NOTE` (unused) |
| `report-readiness.js` | Readiness helpers + hint copy (`REPORT_PENDING_HINT`, `REPORT_GENERATING_HINT`, `PREPARING_INSIGHTS_COPY`) |
| `report-subscales.js` | `visibleSubscales` (hide duplicate single facets) |
| `report-logo.js` | `safeLogoUrl` |
| `mindq-brand-mark.jsx` | MindQ logo mark |
| `use-report-data.js` | Fetch + SWR cache + 2.5 s polling while `generating` (10 min budget, 4-failure cutoff) |
| `report-download-toast.js` | Toast copy after a PDF download (generating / HTML fallback / success) |
| `report-filename.js` | `reportFilename`, `reportsZipFilename`, `uniqueFilename` |
| `use-bulk-report-download.js`, `download-all-reports-button.jsx` | Package-level ZIP download |
| `render-report-pdf.js`, `pdf-pagination.js` | **Legacy client-side PDF** (jsPDF + SVG rasterization, `data-pdf-*` pagination). No longer imported by any page, only by tests (`measure-report-layout.test.js`, `pdf-pagination.test.js`, a mock in `candidate-report.test.jsx`). |

### 3.4 Frontend: pages, routes, API

| File | Role |
|---|---|
| `frontend/src/App.jsx` | Routes: client `candidates/:candidateId` → `ClientCandidateReport`; admin `candidates/:candidateId/report` → `CandidateReportPreview`; admin `candidates/:candidateId` → `CandidateReport` |
| `frontend/src/pages/client/candidate-report.jsx` | HR report page (chrome + `MindQReport`); `onReady` invalidates the dashboard cache |
| `frontend/src/pages/admin/CandidateReportPreview.jsx` | Admin report page, the same layout as the client page |
| `frontend/src/pages/admin/CandidateReport.jsx` | **Different, older ops view.** Built from `adminApi.getCandidateScorecard`, not `report-data`. Shows Executive summary, Strengths, "Risks & anti-patterns", and a per-module question review with answers and correctness. Has a "Download Report" button (same server PDF). Not the MindQ Report layout. |
| `frontend/src/pages/client/report-action.jsx` | Dashboard "View Report" button states |
| `frontend/src/pages/client/package-accordion.jsx` | Mounts "Download All Reports" |
| `frontend/src/lib/clientApi.js` | `getReportData`, `downloadReport`, `downloadPackageReportsZip` |
| `frontend/src/lib/adminApi.js` | `getReportData`, `downloadReport`, `getCandidateScorecard` |
| `frontend/src/lib/download-response.js` | `saveReportResponse`, `saveAttachmentResponse` (reads `X-Report-*` headers) |

### 3.5 Tests covering the report

Backend (`backend/tests/`): `test_candidate_report_data.py`, `test_reports.py`, `test_report_view.py`, `test_report_synthesis.py`, `test_report_synthesis_background.py`, `test_reliable_report_synthesis.py`, `test_partial_report_generation.py`, `test_report_readiness.py`, `test_report_snapshot.py`, `test_report_pdf_cache.py`, `test_report_pdf_prewarm.py`, `test_client_report_pdf.py`, `test_client_reports_zip.py`.

Frontend: `mindq-report.test.jsx`, `use-report-data.test.js`, `report-readiness.test.js`, `report-subscales.test.js`, `report-filename.test.js`, `report-download-toast.test.js`, `pdf-pagination.test.js`, `measure-report-layout.test.js`, `pages/client/candidate-report.test.jsx`, `pages/admin/candidate-report-preview.test.jsx`.

---

## 4. Export / print / PDF behaviour

### 4.1 Paths

| Path | Trigger | Engine | Output |
|---|---|---|---|
| **Single PDF download** | "Download PDF" (client/admin preview), "Download Report" (admin ops view) | Server: `serve_report_pdf` → `ReportService.generate_report_bytes` → WeasyPrint on `report.html` | `MindQ Report - {Candidate Name}.pdf` |
| **HTML fallback** | WeasyPrint native libs missing (`ImportError`/`OSError`) | Same template, raw HTML | `.html` attachment, `X-Report-Type: HTML`, warning toast |
| **Bulk ZIP** | "Download All Reports" | The same `render_report` per candidate (concurrency 3), packed by `report_zip.py` | `{package}.zip`, split into parts of 100 (`X-Report-Zip-Next-Offset`), with `X-Report-Zip-Count` / `-Failed` |
| **PDF prewarm** | ARQ `prewarm_report_pdf` after scoring/synthesis | `render_and_store_report` | Cached in storage; also upserts the JSON snapshot |
| **Browser print** | Ctrl/Cmd+P on the preview page | React `MindQReport` + `@media print` in `REPORT_CSS` | Browser-generated A4 |
| *(legacy)* client raster PDF | none (not wired) | `render-report-pdf.js` (jsPDF) | — |

Response headers on PDF downloads: `Content-Disposition` (ASCII + RFC 5987 UTF-8 filename), `X-Report-Type`, `X-Report-Synthesis-Status`, `X-Report-Cache` (`HIT`/`MISS`/`BYPASS`), `Cache-Control: private, no-store`.

Caching: PDFs are content-addressed (narrative hash + scores hash + template hash + `RENDER_VERSION`). A PDF rendered while `synthesis_status == "generating"` is served but never cached (`BYPASS`). The download toast then says "The executive summary is still being generated. Download again in a minute for the full report."

### 4.2 Sections included

The server PDF and browser print contain **the same sections in the same order** as the on-screen report: header → Executive Summary → Responsible use → Competency Breakdown → Strengths / Areas to explore → Granular Technical Assessment (if any) → Footer.

The page chrome (PageHeader, buttons) is excluded (`print:hidden`). Fields that are returned but not rendered (headline, key takeaways, role alignment, work-environment notes, interview focus areas, verify separately, support suggestions, reliability notes, role relevance, subscale notes) are also absent from every export.

### 4.3 Differences: on-screen vs server PDF (`report.html`) vs browser print

| Aspect | On-screen (React) | Server PDF (WeasyPrint) | Browser print (React) |
|---|---|---|---|
| Page size / margins | A4-width sheet | `@page A4 portrait; margin 15mm 15mm 20mm 15mm` | Same `@page` inside `@media print` |
| Page numbers | — | "Page X of Y" bottom-right (`@bottom-right`, 8pt) | Browser default |
| Footer | Once, at the end | Once, in-flow at the end of the document (table layout) | `position: fixed`, **repeated on every page** via a `table-footer-group` spacer |
| Loading skeletons / "Preparing…" caption | Shown while `generating` | Never (static fallback copy instead) | Hidden (`.mq-preparing { display:none }`, shimmer animation disabled) |
| Exec-summary fallback, `failed` | "An executive summary is not available for this report. All scores below are complete." | "The executive summary could not be completed on the last attempt. It retries automatically when this report is reopened." | Same as on-screen |
| Exec-summary fallback, `generating` | "Competency insights are still being prepared and are added to this report automatically once ready." | "The executive summary is still being generated. Reopen this report in a minute." | Same as on-screen |
| Company name next to logo | Always shown when present | Hidden when a logo is present (`show_company_name`) | Always shown |
| Strengths / Areas layout | CSS grid, two columns | HTML `<table>` with two cells | CSS grid |
| Page-break rules | — | `break-inside: avoid` on the first-page block, groups, rows, question cards; `h2, h3 { break-after: avoid }`; the first group is not glued to the H2 the way React does it | `KEEP_TOGETHER` classes (`break-inside-avoid`) on the first page, the H2 + first group, each group, row, strengths block and question card |
| Facet bar when only `mean` is present | No bar (needs `position_pct`) | `facet_position_pct()` maps a Likert 1–5 `mean` to a bar | No bar |
| Fonts | Poppins via embedded `@font-face` | Poppins TTF from local `FONTS_DIR` | Poppins |
| Logo loading | Remote URL (`safeLogoUrl`) | Fetched through `build_safe_url_fetcher` (host allowlist) | Remote URL |

### 4.4 Legacy pagination contract (still in markup)

`MindQReport` still emits `data-pdf-block` (keep whole), `data-pdf-row` (safe cut point), `data-pdf-footer` (repeat per page) and `data-pdf-print-only` (stripped from raster). The legacy `render-report-pdf.js` / `pdf-pagination.js` raster pipeline consumed these attributes. No live export path uses them now: the server PDF relies on CSS `break-*` rules, and browser print relies on the Tailwind/`REPORT_CSS` break classes.
