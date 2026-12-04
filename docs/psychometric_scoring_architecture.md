# MindQ Psychometric Scoring Architecture

**Platform:** MindQ (Happy Mind Psychometrics)  
**Audience:** Product, clinical, engineering, and stakeholder review  
**Scope:** How raw candidate responses become immutable 0–100 scores, interpersonal style profiles, pillar averages, and narrative report inputs  
**Source of truth:** Backend services under `backend/app/services/` (scoring is never delegated to the LLM)

---

## Executive summary

MindQ separates **measurement** from **narrative**.

1. On assessment submit, the backend grades responses against the stored question bank and persists percentage scores, Likert facet means, and (when applicable) derived profiles on `candidate_progress`.
2. At report time, the backend aggregates completed modules into per-assessment score bars and category averages across the three psychometric pillars (**Cognitive**, **Personality**, **Behavioral**), plus **Technical** when present.
3. Gemini receives those pre-computed numbers as authoritative facts (`assessment_scores_json`) and is instructed—and architecturally constrained—to write prose only. Hallucinated scores cannot become report numbers because scores never round-trip through the model.

```text
Candidate responses
        │
        ▼
 score_assessment_detailed()     ← MCQ / SJT / CRT credits + Likert facets
        │
        ├─► candidate_progress.score
        ├─► candidate_progress.facet_scores
        └─► derived_profile (e.g. IPIP-IPC) when scoring_profile is set
                │
                ▼
 build_module_outcomes()         ← 0–100 module bars + pillar category
        │
        ├─► compute_category_averages()
        ├─► prompt_assessments() → assessment_scores_json
        └─► build_evidence()     → qualitative context (keys stripped)
                │
                ▼
 Gemini ReportSynthesis          ← prose only (summaries, strengths, risks)
                │
                ▼
 MindQ Report                    ← server scores + merged prose
```

---

## 1. Base scoring logic

**Primary module:** `backend/app/services/scoring.py`  
**Trigger:** Candidate submit in `CandidateService` (`score_assessment_detailed` → persist on `candidate_progress`).

### 1.1 Design principles

| Principle | Behavior |
|-----------|----------|
| Server-only keys | Answer keys live on the stored question bank; the candidate runner never sees them. |
| Credit in \[0, 1\] | Gradable items contribute a fractional credit; the module percentage is the mean credit × 100. |
| No fabricated scores | Assessments with **no** gradable items return `score = None` rather than `0`. |
| Likert ≠ right/wrong | Likert items do not affect `score`; they produce `facet_scores` only. |
| Presentation vs measurement | Likert `scale_labels` are display-only; scoring uses the 1–5 index. |

### 1.2 Response extraction

Responses are stored as JSON. The scorer accepts common shapes and unwraps `answer`, `value`, or `selected` when the payload is a dict (`_extract_answer`).

### 1.3 Gradable item types

#### Multiple-choice (MCQ)

- **Credit:** All-or-nothing set equality against `correct_answer`.
- **Single correct:** string → set of one.
- **Multiple valid:** list → order-independent set comparison.
- **Normalization:** Values are trimmed strings; empty tokens are dropped.
- **Result:** `1.0` if the candidate’s set equals the key set; otherwise `0.0`. Missing or empty keys → item skipped (ungradable).

#### Situational judgment (SJT)

- **Credit:** Chosen option’s weight ÷ maximum option weight (best available = 1.0).
- **Inputs:** Parallel `options` and `option_weights` arrays.
- **Edge cases:** Mismatched lengths, non-numeric weights, or `max(weight) ≤ 0` → ungradable (`None`). Blank choice → `0.0`.

#### Cognitive reflection (CRT)

- **Credit:** `1.0` if the answer matches an entry in `accepted_answers`; else `0.0`.
- **Match modes:**
  - `match == "numeric"`: parse floats (commas stripped); compare with relative tolerance `1e-6`.
  - Otherwise: case-folded, whitespace-collapsed exact text match.
- Empty accepted list → ungradable.

### 1.4 Module percentage (gradable items)

\[
\text{score} = \mathrm{round}\!\left(\frac{\sum \text{credits}}{N_{\text{gradable}}} \times 100,\ 2\right)
\]

If \(N_{\text{gradable}} = 0\), `score` is `None`.

This value is written to `candidate_progress.score` at submit time.

### 1.5 Likert scales (facet aggregation)

Likert items use a fixed **1–5** integer scale (`LIKERT_MIN` / `LIKERT_MAX`).

| Step | Rule |
|------|------|
| Validate | Response must be an integer in \[1, 5\]; booleans and out-of-range values are ignored. |
| Reverse scoring | If `reverse_scored` is true: \(\text{value} = 6 - x\) (i.e. \(1+5-x\)). |
| Facet key | `facet`, else `evaluated_competency`, else `"General"`. |
| Aggregate | Per facet: `mean = round(sum / n, 3)`, plus item count `n`. |

**Important:** Likert means are **not** converted to a percentage inside `scoring.py`. Conversion to a 0–100 bar for Likert-only modules happens later in report synthesis (`module_percentage`; see §3).

### 1.6 Worked examples

**MCQ (2 items):** 1 correct, 1 incorrect → credits \(1 + 0\) → **50.00%**.

**SJT:** weights `[1, 2, 3]`, candidate picks the middle option → \(2/3 \approx 0.667\) credit → that item contributes ~66.7% toward the module mean.

**Likert (Extraversion):** answers 5 and 5 (no reverse) → facet `{"mean": 5.0, "n": 2}`; module `score` remains `None` if no MCQ/SJT/CRT items exist.

---

## 2. Advanced psychometric models

Generic scoring produces facet means. **Profile resolvers** turn those means into instrument-specific composites. Resolvers are pure domain logic (no DB/network), registered by `scoring_profile` key, and persisted on `candidate_progress.derived_profile`.

**Package:** `backend/app/services/profiles/`  
**Registry:** `PROFILE_RESOLVERS` in `registry.py`  
**Contract:** `ProfileInputs` → `DerivedProfile` (`complete` | `insufficient_data`)

Currently registered:

| Key | Resolver | Instrument |
|-----|----------|------------|
| `ipip_ipc_v1` | `IpipIpcResolver` | IPIP Interpersonal Circumplex (32 items, 8 octants × 4) |

On submit, `derive_profile_payload()` builds `ProfileInputs` from facet scores and item results, runs `resolve_profile(assessment.scoring_profile, …)`, and stores the JSON dump. Unknown profile keys are logged and skipped so catalog misconfiguration never blocks submission. Resolver exceptions are swallowed after logging: raw scores still persist.

### 2.1 Interpersonal Style Test (IPIP-IPC)

**Module:** `backend/app/services/profiles/ipip_ipc.py`  
**Resolver / version:** `ipip_ipc_v1` / `1.0.0`

#### Octants

Eight IPC octants (Wiggins-style codes):

| Code | Typical pole |
|------|----------------|
| PA | Assured-Dominant |
| BC | Arrogant-Calculating |
| DE | Cold-Hearted |
| FG | Aloof-Introverted |
| HI | Unassured-Submissive |
| JK | Unassuming-Ingenuous |
| LM | Warm-Agreeable |
| NO | Gregarious-Extraverted |

Likert items are authored with `facet` set to the octant code. Base scoring therefore yields `facet_scores["PA"] = {"mean", "n"}`, etc.

#### Data sufficiency

Each octant requires **at least 3** answered items (`MIN_ITEMS = 3`) with a finite mean. Any shortfall → status `insufficient_data` with `missing_octants` listed. No coordinates or style label are produced in that case.

#### Axis projection (Warmth / Dominance)

With octant means \(m_{\cdot}\) and diagonal weight \(\sqrt{2}/2 \approx 0.707\):

\[
\begin{aligned}
Y_{\text{Dominance}} &= m_{\text{PA}} - m_{\text{HI}} + 0.707\,(m_{\text{BC}} + m_{\text{NO}} - m_{\text{FG}} - m_{\text{JK}}) \\
X_{\text{Warmth}} &= m_{\text{LM}} - m_{\text{DE}} + 0.707\,(m_{\text{NO}} + m_{\text{JK}} - m_{\text{BC}} - m_{\text{FG}})
\end{aligned}
\]

Vector length:

\[
r = \sqrt{X^{2} + Y^{2}}
\]

#### Angle and style classification

- If \(r < 0.3\) (**differentiation threshold**): style is **`undifferentiated`**; `angle_deg` and `style_code` are `null` (flat or weakly directional profile).
- Otherwise:
  - \(\theta = \mathrm{atan2}(Y, X)\) in degrees, normalized to \([0, 360)\).
  - Angle is classified into 45° octant bands **before** rounding, so rounding cannot push a vector across a band edge.

| Angle range (°) | Code | Style label |
|-----------------|------|-------------|
| \[337.5, 22.5) wrapping | LM | Warm-Agreeable |
| \[22.5, 67.5) | NO | Gregarious-Extraverted |
| \[67.5, 112.5) | PA | Assured-Dominant |
| \[112.5, 157.5) | BC | Arrogant-Calculating |
| \[157.5, 202.5) | DE | Cold-Hearted |
| \[202.5, 247.5) | FG | Aloof-Introverted |
| \[247.5, 292.5) | HI | Unassured-Submissive |
| \[292.5, 337.5) | JK | Unassuming-Ingenuous |

Persisted `data` (when `complete`) includes rounded `dominance`, `warmth`, `vector_length`, `angle_deg`, `style_code`, `style_label`, and `octant_means`.

#### Downstream use in reports

In JD evidence (`build_evidence` in `jd_scoring.py`):

- If a **complete** interpersonal profile exists, the backend attaches `interpersonal_profile` and **withholds** raw Likert ratings so the model interprets the computed profile instead of re-deriving axes.
- Incomplete / missing profiles fall back to passing raw Likert ratings for qualitative context only.

The Gemini system instruction explicitly states that `dominance`, `warmth`, `angle_deg`, and `style_label` are pre-computed and must not be recomputed.

---

## 3. Category aggregation and score bars

**Primary module:** `backend/app/services/report_synthesis.py`  
**Report assembly:** `backend/app/api/v1/candidate_reports.py`  
**HTTP schema:** `backend/app/schemas/mindq_report.py`

Everything numeric on the MindQ Report is computed here, deterministically. Gemini only supplies prose, merged by stable keys.

### 3.1 The three psychometric pillars (+ Technical)

Internal keys map to display labels:

| Internal key | Report label | Typical item formats |
|--------------|--------------|----------------------|
| `cognitive` | Cognitive | CRT, ability MCQs |
| `personality` | Personality | Likert / trait inventories |
| `behavioral` | Behavioral | SJT |
| `technical` | Technical | Non-psychometric / job-skill modules |

**Resolution order** (`resolve_category`):

1. If `module_kind ≠ psychometric` → **Technical**.
2. Else if catalog `global_modules.assessment_category` is one of the three psychometric keys → use it (case-insensitive).
3. Else infer from item types: Likert → Personality; SJT → Behavioral; otherwise Cognitive.

Only Cognitive, Personality, and Behavioral receive **pillar summaries**. Technical is scored and shown in the breakdown but never gets a pillar narrative.

### 3.2 Per-assessment score bars (`module_percentage`)

For each **completed** assessment:

1. Prefer stored `candidate_progress.score` (gradable MCQ/SJT/CRT path), rounded to **1 decimal**.
2. Else, for Likert-only (or otherwise ungraded) modules, map n-weighted facet means from the 1–5 scale onto 0–100:

\[
\bar{m} = \mathrm{clamp}_{[1,5]}\!\left(\frac{\sum_f \mathrm{mean}_f \cdot n_f}{\sum_f n_f}\right)
\qquad
\text{score} = \mathrm{round}\!\left(\frac{\bar{m} - 1}{5 - 1} \times 100,\ 1\right)
\]

Example: facets mean 5.0 (n=3) and 1.0 (n=1) → weighted mean 4.0 → **75.0%**.

3. Technical modules with only open-ended / AI-graded items may fall back to averaging per-item `ai_score` / keyed MCQ percentages.

Unscorable completed modules keep `score = None` and are **excluded** from breakdown rows and category averages (never shown as 0%).

### 3.3 Module outcomes

`build_module_outcomes` emits one `ModuleOutcome` per completed assessment, in package order, with stable prompt keys `A1`, `A2`, …:

```text
{ key, id, title, category, score, completed_at }
```

These outcomes drive:

- `prompt_assessments` → Gemini score table  
- `compute_category_averages` → pillar score bars  
- `build_competency_breakdown` → per-assessment bars + one-sentence summaries  

### 3.4 Category averages (server-side)

`compute_category_averages(outcomes)`:

- Buckets scored outcomes by category.
- Average = arithmetic mean of module scores in that bucket, rounded to 1 decimal.
- **No imputation:** a pillar appears only if at least one completed assessment in it produced a score. Missing pillars are omitted (not zeroed).
- Output order is fixed: Cognitive → Personality → Behavioral → Technical.

Example shape:

```json
{
  "Cognitive": 72.5,
  "Personality": 81.0,
  "Behavioral": 64.0
}
```

### 3.5 Descriptive bands (fallback prose only)

When Gemini is unavailable, deterministic fallback sentences use score bands:

| Score | Band |
|------:|------|
| ≥ 80 | exceptional |
| ≥ 65 | strong |
| ≥ 50 | moderate |
| ≥ 35 | developing |
| &lt; 35 | emerging |

Bands never replace the numeric score; they only template fallback narrative.

### 3.6 Report payload fields

| Field | Source | Nature |
|-------|--------|--------|
| `category_averages` | `compute_category_averages` | Authoritative numbers |
| `competency_breakdown[].score` | `ModuleOutcome.score` (clamped 0–100) | Authoritative numbers |
| `competency_breakdown[].performance_summary` | Gemini or fallback | Prose |
| `category_summaries` | Gemini or fallback (psychometric pillars only) | Prose |
| `executive_summary`, `strengths`, `risks_and_antipatterns` | Gemini | Prose |

---

## 4. The LLM synthesis boundary

**Services:** `backend/app/services/jd_scoring.py`, `backend/app/prompts/jd_scoring.py`  
**Prose schema:** `backend/app/schemas/jd_evaluation.py` (`ReportSynthesis`)  
**Invariant (schema docstring):** *Scores, categories, and averages are computed server-side and never round-trip through the model, so a hallucinated number can never reach a report.*

### 4.1 Separation of concerns

| Layer | Owns | Must not |
|-------|------|----------|
| `scoring.py` + profile resolvers | Credits, facet means, IPC coordinates / styles | Call Gemini |
| `report_synthesis.py` | Module %, category averages, score table, merge keys | Invent narrative |
| Gemini (`ReportSynthesis`) | Executive summary, strengths, risks, one sentence per assessment, pillar prose | Invent, recompute, or contradict scores; emit fit % or hire/no-hire |
| Report API | Assemble `MindQReport` from server numbers + merged prose | Trust model-supplied percentages |

### 4.2 What the model receives

`score_against_jd_with_model` builds the user prompt via `build_user_prompt(…, assessment_scores_json=…, evidence_json=…)`:

1. **`assessment_scores` (JSON)** — output of `prompt_assessments(outcomes)`:

   ```json
   [
     {
       "assessment_key": "A1",
       "assessment_name": "Cognitive Reflection Test",
       "category": "Cognitive",
       "score": 75.0
     }
   ]
   ```

   Only completed, scored assessments are included. These values are ops/server-authored context (not fenced as untrusted candidate text).

2. **`assessment_evidence` (JSON)** — `build_evidence(…)`:
   - Public prompts and candidate answers.
   - SJT: chosen option + **credit** (weights never sent).
   - CRT: answer + **reasoning** label (`reflective` / `intuitive` / `unanswered` / `ungraded`).
   - Interpersonal: complete `interpersonal_profile` when available (raw Likert withheld).
   - Answer-key fields (`correct_answer`, `is_correct`) are stripped and asserted absent (`assert_no_answer_key_fields`).
   - Candidate free text is fenced as untrusted data (`fence_untrusted`).

### 4.3 Explicit prohibitions in the system instruction

The Gemini system prompt (`SYSTEM_INSTRUCTION`, prompt version `mindq-report-v2`) requires that:

- Scores in `assessment_scores` are **authoritative**; the model must never change, recompute, or contradict them.
- No overall hiring recommendation and **no Candidate Fit score**.
- Do not invent scores, percentages, or comparisons against other candidates.
- Echo `assessment_key` / `assessment_name` / pillar category names exactly; do not add assessments or a Technical pillar summary.
- Treat SJT `credit`, CRT `reasoning`, and IPIP `interpersonal_profile` fields as pre-computed facts.
- Output is constrained to a prose-only JSON schema (`REPORT_SYNTHESIS_JSON_SCHEMA`) with **no score fields**.

### 4.4 Merge strategy (prose onto facts)

After generation:

1. Server outcomes remain the score source of truth.
2. Gemini sentences are joined by `assessment_key` (`summaries_by_key`) and pillar name (`summaries_by_category`).
3. Missing sentences → deterministic fallback templates that **embed the already-computed score**.
4. Missing pillar prose → fallback built from the same category average logic.
5. Cache key = SHA-256 of `(PROMPT_VERSION, JD hash, outcomes_fingerprint)`; any score or prompt change invalidates the synthesis.

### 4.5 Architectural guarantee

Even if the model mentions a wrong percentage in free text, the UI/PDF **score bars and category averages** are taken exclusively from `ModuleOutcome` / `compute_category_averages`. The structured synthesis type (`ReportSynthesis`) cannot carry a numeric score field into persistence. That is the hard boundary between psychometrics and language generation on MindQ.

---

## Appendix A — Key source files

| Concern | Path |
|---------|------|
| Base grading | `backend/app/services/scoring.py` |
| Submit + persist | `backend/app/services/candidate_service.py` |
| IPIP-IPC | `backend/app/services/profiles/ipip_ipc.py` |
| Profile registry | `backend/app/services/profiles/registry.py` |
| Outcomes, averages, prompt table | `backend/app/services/report_synthesis.py` |
| Evidence + Gemini orchestration | `backend/app/services/jd_scoring.py` |
| Prompt / prohibitions | `backend/app/prompts/jd_scoring.py` |
| Prose-only synthesis schema | `backend/app/schemas/jd_evaluation.py` |
| Report HTTP schema | `backend/app/schemas/mindq_report.py` |
| Report assembly | `backend/app/api/v1/candidate_reports.py` |

## Appendix B — Persistence fields (candidate progress)

| Column | Contents |
|--------|----------|
| `score` | Percentage over gradable items, or `NULL` |
| `facet_scores` | `{facet: {mean, n}}` from Likert |
| `derived_profile` | Versioned resolver output (e.g. IPIP-IPC) |
| `status` | Must be `COMPLETED` to enter report outcomes |

## Appendix C — Glossary

| Term | Meaning |
|------|---------|
| Credit | Per-item contribution in \[0, 1\] before percentage aggregation |
| Facet | Likert subscale key (trait name or IPC octant code) |
| Module outcome | One completed assessment resolved for reporting (`A*`) |
| Pillar | Cognitive / Personality / Behavioral grouping |
| Derived profile | Instrument-specific composite from facet means |
| Synthesis | Gemini-generated narrative merged onto server scores |

---

*Document generated from the MindQ backend scoring implementation. Numeric formulas and boundaries above reflect the code paths in `scoring.py`, `profiles/ipip_ipc.py`, `report_synthesis.py`, and `jd_scoring.py`.*
