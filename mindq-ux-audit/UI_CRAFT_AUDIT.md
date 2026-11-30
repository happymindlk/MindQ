# MindQ UI Craft & Anti-Vibe-Code Audit

**Scope:** `frontend/src/**` (non-test) and `frontend/index.html`, read-only. Branch `qa` @ `97bea13`, audited 2026-11-27.
**Method:** I ran a grep sweep for each of the 18 criteria and then read every routed page plus the shared primitives by hand. All paths are relative to the repo root. Line numbers are exact at that commit.

**Severity = visual/UX impact.** **H** means users notice it, it breaks a theme or layout, or it risks data loss. **M** means it is visibly inconsistent or degraded. **L** is polish or hygiene.

---

## 0. Executive summary

| # | Finding | POV | Sev |
|---|---------|-----|-----|
| 1 | The Assessment Builder's answer editors hard-code dark "neon" colours (`bg-slate-950`, `text-cyan-300`, `border-slate-800`) with no `dark:` variants. In light mode they render as black islands with a cyan glow inside a white modal. | Admin | **H** |
| 2 | Deleting a saved question fires the API immediately. There is no confirm and no undo. | Admin | **H** |
| 3 | Assessment History's nested candidate grid uses a fixed 6-column grid with `pl-14` and no overflow handling, and every company row carries an inline HR-invite form. Both break below 768px. | Admin | **H** |
| 4 | The Suite Builder header has 6 controls in a non-wrapping flex row on a fixed `h-[calc(100vh-5.5rem)]` canvas. The primary/secondary roles are inverted: "Update Draft" is primary, "Publish" is secondary. | Admin | **H** |
| 5 | HR candidate table: every row has a filled primary "View Report", and every package has a filled "Copy Candidate Link". That is N primary CTAs per screen. | HR | **H** |
| 6 | `friendlyErrorMessage()` exists (`frontend/src/lib/friendly-error.js:20`) but only 6 files use it. About 40 call sites put `err.message` straight into banners and toasts, including the Candidate and HR portals. | All | **H** |
| 7 | No route sets `document.title`. Every tab reads "MindQ". `index.html` has no OpenGraph, Twitter, `theme-color` or apple-touch-icon metadata. | Shell | **M** |
| 8 | Brand hex `#7048E2` and its hover shades are hard-coded in about 35 places, even though a `--color-primary` token exists. The core primitives (`Card`, `Input`, `DataTable`, `Skeleton`, `Badge`) bypass the `border-border` token. | All | **M** |
| 9 | Filters, tabs and search are kept only in `useState` on every list page (Library, History, Corporates dashboard, HR dashboard). | Admin/HR | **M** |
| 10 | Six files are dead code: `Chatbot.jsx`, `ui/Drawer.jsx`, `ui/Tooltip.jsx`, `hooks/useApi.js`, `hooks/useAutosave.js`, `CandidateTracker.jsx`. There are also unused legacy CSS tokens. | Shell | **L** |

**What already passes** (no action needed):
- All modals and drawers use Radix Dialog, so `Esc` close and focus trap work everywhere. The session-lock modal blocks dismissal on purpose.
- Every modal form is a real `<form>` with `form={formId}` submit, so Enter works.
- `tabular-nums` / `.tabular-data` is applied to nearly every timer, score and count.
- Initial page loads use skeletons, not spinners. The exceptions are three bare "Loading..." screens (S-5).
- There are no `light:` classes.
- Generic AI copy ("Supercharge", "Unlock", "Seamless") is absent.
- A global `:focus-visible` outline in `index.css` gives keyboard users a ring even where a component omits one.

---

## 1. Shared / Shell

### High
**S-1 Raw error strings reach users. The helper exists but isn't used.**
- `frontend/src/lib/friendly-error.js:20` hides 5xx errors and technical patterns, but only AccountSettings, ResetPassword, ForgotPassword, SuiteBuilder (partial), corporate-detail and share-with-candidates-modal call it.
- Shared call sites that pass `err.message` through raw:
  - `frontend/src/components/InviteCandidateForm.jsx:46`
  - `frontend/src/components/SupportModal.jsx:175`
- The per-POV sites are listed under HR-H2, C-H1 and A-M7.
- `ApiError` (`frontend/src/lib/api-error.ts:50-60`) passes through any server `detail` string, including 5xx bodies and raw Pydantic `msg`. Unless the helper filters it, that text is shown verbatim.
- **Fix:** replace `err.message || 'X'` with `friendlyErrorMessage(err, 'X')` everywhere.

### Medium
**S-2 No dynamic `document.title`.**
- `grep document.title` returns nothing. `frontend/index.html:16` is a static `<title>MindQ</title>`.
- HR users with several candidate reports open see identical tabs.
- **Fix:** add a small `usePageTitle(title)` hook, called from `PageHeader` and the shells.

**S-3 Missing share and install metadata.**
- `frontend/index.html:4-16` has a favicon and a description only.
- Missing: `og:title`, `og:description`, `og:image`, `twitter:card`, `theme-color` (one per colour scheme) and `apple-touch-icon`.
- Candidate invite links pasted into WhatsApp or email clients render without a preview.

**S-4 Core primitives bypass the theme tokens.**
- These hard-code `border-slate-200 dark:border-neutral-800` instead of `border-border`:
  - `frontend/src/components/ui/Card.jsx:4-7`
  - `frontend/src/components/ui/Input.jsx:31`
  - `frontend/src/components/ui/DataTable.jsx:61,64,95`
  - `frontend/src/components/ui/Skeleton.jsx:9,19,23,28,44,51,65`
  - `frontend/src/components/ui/MetricStrip.jsx:21`
  - `frontend/src/components/ui/PageHeader.jsx:13` (`text-neutral-500` instead of `text-muted`)
- `frontend/src/components/ui/Badge.jsx:3-30` uses raw palette colours. That is acceptable for status hues, but `NEUTRAL` should use the tokens.
- **Result:** a mix of slate and neutral greys. Every page inherits the drift.

**S-5 Bare full-screen "Loading..." text.**
- Plain centred text, with no shell skeleton:
  - `frontend/src/App.jsx:53-58`
  - `frontend/src/components/ProtectedRoute.jsx:43`
  - `frontend/src/pages/PendingApproval.jsx:42-47`
- `frontend/index.html:20` has a pre-hydration fallback of `Loading MindQ…` in unstyled body text.

**S-6 The shell title duplicates the page H1, and the nav label doesn't match the page.**
- `frontend/src/components/Layout.jsx:217-219` prints `shellTitle` ("Standard Library", "Assessment History") directly above an identical `PageHeader` H1.
- The nav item "Dashboard" (`Layout.jsx:32`) opens a page titled "Manage Corporates" (`frontend/src/pages/admin/Dashboard.jsx:201`).

**S-7 Inconsistent card radius and elevation.**
- Counts: `rounded-md` ×116, `rounded-lg` ×87, `rounded-xl` ×23, `rounded-2xl` ×8, `shadow-sm`/`shadow-lg` ×18.
- Package cards use `rounded-2xl p-6 shadow-sm` (`frontend/src/pages/admin/corporates/corporate-package-card.jsx:41`). Corporate cards on the previous screen use `rounded-lg`, no shadow, and `h-24` (`corporate-card.jsx:55`).

### Low
**S-8 Off-grid spacing.**
- 20px steps (`*-5`), which are off the 8px rhythm:
  - `frontend/src/components/LegalPolicyModal.jsx:34`
  - `frontend/src/pages/admin/Login.jsx:44,56,111`
  - `frontend/src/pages/admin/ForgotPassword.jsx:53,69`
  - `frontend/src/pages/admin/ResetPassword.jsx:116,135`
- Arbitrary sizes:
  - `frontend/src/pages/admin/SuiteBuilder.jsx:243` (`h-[40px]`), `:1338` (`h-[96px]`), `:1446` (`h-[48px]`)
  - `frontend/src/pages/admin/Corporates.jsx:154` (`max-w-[7.5rem]`)
- Off-scale type: `text-[10px]` and `text-[11px]` appear in about 30 places. Make one `text-2xs` token.
- 2px half-steps (`gap-1.5` ×45, `py-2.5` ×19, `px-2.5` ×18) are fine inside dense controls. Don't chase them.

**S-9 Dead code and CSS.**
- Files with no non-test importer:
  - `frontend/src/components/Chatbot.jsx`, which is also dark-only (hard-coded `bg-slate-900`)
  - `frontend/src/components/ui/Drawer.jsx`
  - `frontend/src/components/ui/Tooltip.jsx`
  - `frontend/src/hooks/useApi.js`
  - `frontend/src/hooks/useAutosave.js`
  - `frontend/src/pages/admin/CandidateTracker.jsx`
- `frontend/src/features/mindq-report/render-report-pdf.js` is only imported by tests. Check that it isn't loaded dynamically before you remove it.
- Unused theme aliases: `frontend/src/index.css:40-50` (`--color-primary-50…950`) and `:52-54` (`--color-surface-900/800/700`). There are 0 usages.
- Stale comment: `frontend/src/components/Layout.jsx:5` says "Corporates nav hidden for stakeholder demo", but the `/admin/corporates` route still exists (`App.jsx:102`) and has no entry point.

**S-10 Icon buttons with no explicit `focus-visible:` class.** The global outline covers them. This is only a consistency issue:
- `frontend/src/components/Layout.jsx:168`
- `frontend/src/pages/PendingApproval.jsx:150`

**S-11 No Cmd/Ctrl+K.**
- Admin has 4 nav destinations, plus companies, suites and candidates spread across nested accordions.
- A quick-jump palette would save the 3-level History drill-down.
- Low priority, after the other batches.

---

## 2. Candidate Portal (`/portal/*`, `PortalLayout`)

### High
**C-H1 Raw error text in front of candidates.**
- `frontend/src/pages/portal/TestRunner.jsx:332` (`setLockDetail(err.message …)`), shown as the EmptyState description at `:415`
- `frontend/src/pages/portal/TestRunner.jsx:335`
- `frontend/src/features/assessment-runner/assessment-runner.tsx:96`
- `frontend/src/features/assessment-runner/runner-error-boundary.tsx:82-83` builds `` `${err.message}. Your answers…` ``. A message that already ends in `.` produces `..`.
- `frontend/src/features/candidate-auth/use-candidate-otp-login.ts:23`
- `frontend/src/pages/portal/TestDashboard.jsx:83` shows `loadError`.

### Medium
**C-M1 Hard-coded brand hex instead of `bg-primary` / `ring-primary`.**
- `frontend/src/pages/portal/Login.jsx:15,21,129,153,221,312,322,333,370,391,400`
- `frontend/src/features/assessment-runner/assessment-runner.tsx:695,712,745`. The main "Next question" button at `:745` re-implements `Button` with hex values.
- `frontend/src/features/assessment-runner/module-ready-screen.tsx:69`
- `Login.jsx:23-85` also ships its own inline SVG icon set (`IconKey`, `IconUser`, `IconMail`, `IconArrow*`, `IconRefresh`, `IconSpinner`), which duplicates lucide.

**C-M2 Nested cards.**
- `frontend/src/features/assessment-runner/assessment-runner.tsx`:
  - `:681` is the question `section` card.
  - `:691` is a `rounded-xl` bordered disclaimer card inside it.
  - `:707` is a further bordered disclaimer `p`.
  - That is three surfaces deep on the screen candidates look at most.
- `frontend/src/pages/portal/Login.jsx:240` is an elevated `Card` containing a bordered notice box at `:294`.

**C-M3 Decorative icon bloat.**
- `frontend/src/pages/portal/Guidelines.jsx:112,129` puts a boxed icon tile next to every section heading.
- `frontend/src/components/ui/StatusTile.jsx:237-238,247,252,274,279` puts 4–5 icons on each test tile: tile icon, clock in the pill, arrow, lock and badge dot. Keep the badge and the arrow.
- `frontend/src/pages/portal/Login.jsx:248-285` gives every input a leading icon. `IconUser` appears twice, for first and last name.

**C-M4 Question label outranks the question.**
- `frontend/src/features/assessment-runner/assessment-runner.tsx:712` renders "Question 3 of 20" as an H2 at `text-lg/xl`, `font-semibold`, in brand colour.
- That is the same size as the prompt at `:715`.
- **Fix:** make it a `text-xs text-muted tabular-nums` eyebrow.

**C-M5 Truncation.**
- `frontend/src/pages/portal/TestDashboard.jsx:112`: `Hello, ${candidate_name}` goes into `PageHeader`, whose H1 has no `break-words`/`truncate` (`PageHeader.jsx:12`). A 50-character name pushes the "Updating…" indicator off the row.
- `frontend/src/components/ui/StatusTile.jsx:259`: the tile title has no `line-clamp-2`, while the description does.

### Low
**C-L1 Copy.**
- `Guidelines.jsx:134` has an all-caps H2 ("CANDIDATE NOTICE & …"). Use sentence case. The heading's role already provides the emphasis.
- `assessment-runner.tsx:757` renders the confidentiality notice as `font-bold italic text-slate-400`, which is low contrast in light mode.
- `assessment-runner.tsx:752`: "Please answer to continue." is fine.

**C-L2 Missing explicit focus states.** `assessment-runner.tsx:793,802` (the confirm dialog's "Review answers" / "Confirm submit") have no `focus-visible:` classes. The global outline covers them.

**C-L3 No keyboard flow in the runner.** Enter doesn't trigger Next and there are no number-key shortcuts for MCQ options. This is optional, but it would speed up timed tests.

---

## 3. HR / Client Portal (`/client/*`, `ClientLayout`, `/client/review/:token`)

### High
**HR-H1 Competing primary CTAs.**
- `frontend/src/pages/client/candidate-table.jsx:67` gives every candidate row a filled `bg-primary` "View Report" button.
- `frontend/src/pages/client/candidate-share-banner.jsx:71` gives every package a filled `bg-indigo-600` "Copy Candidate Link". That is also a raw palette colour, not `bg-primary`.
- With 3 suites expanded and 10 candidates each, that is about 33 primary buttons on one screen.
- **Fix:**
  - Make row actions ghost or text links, or make the whole row clickable as `DataTable` already supports.
  - Keep the banner's copy action as secondary.

**HR-H2 Raw error strings.**
- `frontend/src/pages/client/login.jsx:95,123,133`
- `frontend/src/pages/client/Review.jsx:28` (shown as the EmptyState description at `:72`) and `:53`
- `frontend/src/pages/client/candidate-report.jsx:33` (toast)
- `frontend/src/pages/client/dashboard.jsx:74`

### Medium
**HR-M1 Search lives only in local state.**
- `frontend/src/pages/client/use-client-dashboard.js:23` keeps `search` in `useState`, and the expanded set is in `dashboard.jsx:21`.
- Refresh, Back, or sharing the URL loses the filtered view.
- **Fix:** `?q=` via `useSearchParams`.

**HR-M2 Nested cards.**
- `frontend/src/pages/client/package-accordion.jsx` nests a bordered accordion `li`, then the bordered share banner (`candidate-share-banner.jsx:46`), then the bordered table (`candidate-table.jsx:29`). That is three nested borders.
- `frontend/src/pages/client/Review.jsx:104` is a bordered `ol`, and every MCQ option is another bordered box at `:121`.
- `frontend/src/pages/client/candidate-report.jsx:75-76`: a paper-on-desk report preview is intentional. It is acceptable, but the outer `border` + `bg-surface-raised` + `p-8` frame could be dropped.

**HR-M3 Empty and no-result states without actions.**
- `frontend/src/pages/client/dashboard.jsx:98-102`: "No suites or candidates match "{search}"" has no "Clear search" button.
- `frontend/src/pages/client/Review.jsx:107`: "No technical items" has a title only, with no context.
- `Review.jsx:72`: the title "Unavailable" is generic. Something like "This review link has expired or was revoked" would explain it.

**HR-M4 Truncation.**
- `frontend/src/pages/client/candidate-table.jsx:49`: the name cell has no `truncate`/`max-w`. The email cell at `:50` does.
- `frontend/src/pages/client/candidate-report.jsx:45`: the candidate name goes into the `PageHeader` H1 with no wrap control (see C-M5).

**HR-M5 Off-token colours.**
- `frontend/src/pages/client/dashboard.jsx:56` (`focus:border-indigo-600 focus:ring-indigo-600`)
- `frontend/src/pages/client/package-accordion.jsx:41` (`bg-indigo-600` progress bar)
- `frontend/src/pages/client/Review.jsx:101`: `text-rose-400` has no light-mode variant and fails contrast on white.

### Low
**HR-L1 Decorative label icons.** `frontend/src/pages/client/candidate-share-banner.jsx:50,59` put `Link2` and `KeyRound` icons inside `<dt>` labels.

**HR-L2 Duplicate status vocabulary.** `client-status-badge.jsx` and `Badge.jsx` both define status hues. Consolidate them.

---

## 4. Admin Portal (`/admin/*`, `Layout`)

### High
**A-H1 Assessment Builder renders dark-only colours in light mode.**
- The modal and drawer surfaces are theme-aware (`bg-surface`): `frontend/src/features/assessment-builder/components/primitives.tsx:181` and `neon-drawer.tsx:31`.
- Their children hard-code dark values with no `dark:` prefix:
  - `answer-builders/crt-builder.tsx:19,63`
  - `answer-builders/likert-builder.tsx:55,66,75,135`
  - `answer-builders/mcq-builder.tsx:26,37,57,86,108`. Line 37 includes `shadow-[0_0_12px_rgba(6,182,212,0.25)]`, a cyan "neon" glow.
  - `answer-builders/sjt-builder.tsx` uses the same pattern.
  - `question-editor-modal.tsx:149-183`: a `border-slate-800` tab strip and a `bg-slate-950/80` preview pane.
  - `live-preview-drawer.tsx:92,107,129,138`
  - `media-drop-zone.tsx:61,85,113`
  - `markdown-preview.tsx:20`
- **Result:** black panels and cyan text inside a white dialog. This is the most visible vibe-code artefact in the app.
- **Fix:** map these to `bg-surface-raised`, `border-border`, `text-muted` and `text-primary-text`, and drop the glow shadows.

**A-H2 Deleting a saved question has no confirmation.**
- `frontend/src/features/assessment-builder/components/module-editor-drawer.tsx:527` calls `onRemoveQuestion` (`:326-334`) → `detail.removeQuestion` → API, then shows a success toast.
- There is no confirm and no undo, and the button sits right next to "Edit" (`:516`).
- **Fix:** reuse the `Modal` confirm pattern from `AssessmentHistory.jsx:700-734`, or offer an undo toast.

**A-H3 Assessment History breaks on tablet and mobile.**
- `frontend/src/pages/admin/AssessmentHistory.jsx:539-541,544,559` use a fixed `grid-cols-[1.4fr_0.8fr_0.5fr_0.5fr_0.7fr_0.4fr]`. It sits inside `pl-14` (`:516`) inside `pl-8` (`:461`) and has no `overflow-x-auto`. Below ~900px the columns collapse to unreadable widths.
- `:396-427` puts the inline HR-invite form (`HrInviteInline`, `:103-134`, with a `w-40 sm:w-48` input and a "Send Access" button) on every company row. At 375px the company name is squeezed to a few characters.
- **Fix:**
  - Below `md`, stack candidate rows as cards, or wrap the grid in `overflow-x-auto` with a `min-w`.
  - Move HR invite into the expanded panel or a modal.

**A-H4 Suite Builder header and CTA hierarchy.**
- `frontend/src/pages/admin/SuiteBuilder.jsx:1097-1151` is `flex items-center justify-between` with no `flex-wrap`. It holds the H1, a badge, the save status, "Live Preview", "Update Draft", "Discard Draft" and "Publish", which overflow below about 1100px.
- `:1128` "Update Draft" is primary while `:1143` "Publish", the actual goal, is `secondary`.
- `:1403` "Add" in the library picker is another primary.
- `:1096` sets `h-[calc(100vh-5.5rem)] min-h-[32rem]` on a layout that stacks the two panes in `grid-cols-1` below `lg` (`:1180`). Each pane gets about half the viewport, and both panes scroll internally on phones.

**A-H5 Two equal-weight primaries on the Corporates dashboard.**
- `frontend/src/pages/admin/Dashboard.jsx:63` "Search" (`variant="primary"`) and `:206` "Create Corporate" (`variant="accent"`, which is styled the same as primary per `Button.jsx:6-9`) are both visible.
- **Fix:**
  - Search should be secondary, or filter as you type, which `filterCorporates` already supports.
  - `frontend/src/pages/admin/corporates/corporate-package-card.jsx:75` gives every package card an accent "Share with HR". On `corporate-detail`, that means N primaries.

### Medium
**A-M1 List state isn't in the URL.**
- `frontend/src/pages/admin/AssessmentLibrary.jsx:39-40` (`search`, `activeTab`)
- `frontend/src/pages/admin/AssessmentHistory.jsx:152` (`search`) and `:145-146` (expanded sets, even though `:companyId/:packageId` route params exist and could drive the expansion)
- `frontend/src/pages/admin/Dashboard.jsx:81-82` (`draftKeyword`/`appliedKeyword`)
- `frontend/src/pages/admin/SuiteBuilder.jsx:317` (library search, lower priority)
- `frontend/src/components/ui/DataTable.jsx:21` (sort, lower priority)
- `assessment-builder-workspace.tsx:41` already does this correctly for the open module, so follow its pattern.

**A-M2 Bare empty states.**
- `AssessmentHistory.jsx:381`: `<EmptyState icon={Building2} title="No companies" />` has no description and no action. It is also the message shown when a search matches nothing.
- `AssessmentHistory.jsx:527-531`: "No candidates" has no description. The invite form is above it, but the empty state doesn't point to it.
- `frontend/src/pages/admin/CandidateReport.jsx:338,361`: bare muted `<p>` text.
- `frontend/src/features/assessment-builder/components/module-library-hub.tsx:165-168`: while searching, every category section renders its own dashed "No modules match this search." box. That is 5+ identical boxes. Show one combined no-results state instead.

**A-M3 Nested cards.**
- `AssessmentHistory.jsx` stacks a bordered `ul` (`:385`), a tinted panel (`:431`), another tinted panel (`:516`) and a bordered candidate `ul` (`:534`). That is 3–4 surfaces deep.
- `frontend/src/pages/admin/corporates/corporate-detail.jsx:238`: the profile header is a `rounded-2xl p-6 shadow-sm` card. It doesn't need a card at all.
- `SuiteBuilder.jsx:1438`: bordered custom-question cards inside the bordered section card at `:1208`.

**A-M4 Hard-coded brand hex.**
- `frontend/src/features/assessment-builder/components/primitives.tsx:52,54,123`. The builder's own `Button` duplicates `components/ui/Button.jsx` using hex values.
- `module-editor-drawer.tsx:72,155,419,482,494,521`
- `module-settings-panel.tsx:128,237,276`
- `clone-version-dialog.tsx:49`
- `frontend/src/pages/admin/corporates/corporate-package-card.jsx:15`
- `frontend/src/pages/admin/Corporates.jsx:16`: `DEFAULT_BRAND = '#7C3AED'` doesn't match the actual brand `#7048E2` (`index.css:28`). Lines 17-22 are preview constants, which are legitimate.

**A-M5 Pending Approval page is off-system.**
- `frontend/src/pages/PendingApproval.jsx`:
  - `:137` uses `bg-gray-50 dark:bg-[#0A0A0A]` and the `gray-*` palette, which is used nowhere else.
  - `:140-143` uses a hand-made ShieldCheck + "MindQ" text logo instead of `BrandLogo`.
  - `:189` forces `!bg-violet-600 hover:!bg-violet-500` with `!important`.
  - Sign-out appears twice, at `:147` and `:207`.

**A-M6 Truncation.**
- `frontend/src/pages/admin/corporates/corporate-modal.jsx:66-72`: HR email chips in a `flex-wrap` have no `max-w`/`truncate`/`break-all`. A 50-character email overflows the `max-w-lg` modal.
- `CandidateReport.jsx:273` puts `full_name` in the `PageHeader` H1 (see C-M5).
- `SuiteBuilder.jsx:122`: the company picker option has no truncate.
- `frontend/src/features/package-schedule/extend-deadline-modal.jsx:59`: the package title has no truncate.

**A-M7 Raw error strings.**
- `AssessmentHistory.jsx:96,205,220,234,303,325,349`. They are rendered raw at `:133` and `:373-375`.
- `CandidateReport.jsx:178,242`
- `CandidateReportPreview.jsx:39`
- `Corporates.jsx:321,350`
- `Dashboard.jsx:128` and its error panel at `:147`
- `corporate-modal.jsx:292`
- `share-package-modal.jsx:199`
- `SuiteBuilder.jsx:1057`
- Assessment builder: `assessment-builder-workspace.tsx:80,101`, `module-editor-drawer.tsx:236,322`, `live-preview-drawer.tsx:42`, `use-module-detail.ts:52`, `media-drop-zone.tsx:149`

**A-M8 Unconstrained prose.**
- `CandidateReport.jsx:357` (assessment notes) and `:318-329` (strengths and risks) span the full admin content width. On a 1440px screen that is about 150 characters per line.
- `:310` uses `max-w-3xl`, which is roughly 100ch at `text-sm`.
- **Fix:** use `max-w-prose` / `max-w-[65ch]`.
- No file in `src/` uses `max-w-prose`.

**A-M9 Decorative icon bloat.**
- `module-library-hub.tsx:144`: a bordered icon tile next to every section H2.
- `AssessmentHistory.jsx:408,473`: `Building2` and `Package` icons on every row, next to the chevron, which already shows the hierarchy.
- `AssessmentHistory.jsx:632` uses an `X` (close) glyph for "Delete candidate". Next to `RotateCcw` it reads as "dismiss". Use `Trash2`, which is already used for delete elsewhere.

### Low
**A-L1 Destructive actions with weaker safeguards.**
- `SuiteBuilder.jsx:1488-1497` removes a custom question from autosaved draft state with no undo.
- `SuiteBuilder.jsx:1065` uses native `window.confirm` for Discard Draft. Every other destructive flow uses the styled `Modal`.
- `media-drop-zone.tsx:78-86` removes media instantly.
- Already compliant, for reference:
  - corporate delete (`Dashboard.jsx:230`)
  - package delete (`corporate-detail.jsx:289`)
  - candidate reset/delete (`AssessmentHistory.jsx:664,700`)
  - module archive with a typed "DELETE" (`archive-dialog.tsx:19`)

**A-L2 Microcopy.**
- `Dashboard.jsx:57`: the placeholder "Keyword" could say "Search companies or HR email".
- `SuiteBuilder.jsx:1113`: when saved, the indicator reads "Draft" with a check. It should say "Saved".
- `AssessmentLibrary.jsx:16-18`: a literal "+ New …" text prefix, while every other CTA uses a `Plus` icon.
- "Something went wrong. Try again." appears at `Dashboard.jsx:128` and `corporate-modal.jsx:292`. Say what failed.

**A-L3 Missing explicit focus states** (the global outline covers them):
- `AssessmentHistory.jsx:496,597,614,630`
- `SuiteBuilder.jsx:205,218,1483,1494`
- `CandidateReport.jsx:126`
- `module-editor-drawer.tsx:482`
- `clone-version-dialog.tsx:35`

**A-L4 Initial-load spinner.** `live-preview-drawer.tsx:129` shows a cyan `Loader2` with "Building candidate preview…" while the preview iframe area stays blank. A frame-sized skeleton would be better.

---

## 5. Suggested fix batches (small, test-safe)

`frontend/src` has 279 test files. I checked which copy strings the tests assert. Only `"Something went wrong. Please try again."` (`pages/admin/account-settings.test.jsx:130`) overlaps with the copy fixes below, so don't change that string in AccountSettings. `lifecycle-dialogs.test.tsx` covers the builder confirm dialogs: run it after A-H2.

| Batch | Items | Risk | Notes |
|---|---|---|---|
| **1. Error hygiene** | S-1, C-H1, HR-H2, A-M7 | Low | Mechanical swap to `friendlyErrorMessage`. Tests that assert a specific server message on a 4xx keep passing, because the helper passes 4xx text through. |
| **2. Builder theme fix** | A-H1, A-M4 (builder files only) | Low–Med | Class-only changes in `features/assessment-builder/**`. Check the screens in both themes. |
| **3. Destructive safety** | A-H2, A-L1 | Low | Add a `Modal` confirm. Run `lifecycle-dialogs.test.tsx` and the module-editor tests. |
| **4. CTA hierarchy** | HR-H1, A-H4 (variants only), A-H5 | Low | Variant swaps. Tests that query by role/name are unaffected. |
| **5. Responsive** | A-H3, A-H4 (wrap/height) | Med | AssessmentHistory restructure. Snapshot-free, but check the History tests' row queries. |
| **6. URL state** | A-M1, HR-M1 | Med | Wrap tests in `MemoryRouter` with `initialEntries` where they render these pages. |
| **7. Tokens & primitives** | S-4, C-M1, HR-M5, A-M5, S-7 | Low | Class-only. Do the primitives first, because every page inherits them. |
| **8. Empty states, truncation, prose** | A-M2, HR-M3, C-M5, HR-M4, A-M6, A-M8, S-5 | Low | Add `truncate`/`break-words` to the `PageHeader` H1 once to fix 4 call sites. |
| **9. Layout polish** | C-M2, HR-M2, A-M3, C-M3, A-M9, C-M4, S-6 | Low | Removes wrappers and icons. Visual only. |
| **10. Meta & hygiene** | S-2, S-3, S-8, S-9, S-11 | Low | Delete dead files only after `vitest run` is green, and confirm with a grep that `render-report-pdf.js` isn't loaded dynamically. |
