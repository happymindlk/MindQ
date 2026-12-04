-- =============================================================================
-- candidate_overview: compute per-candidate aggregates once per row
-- =============================================================================
-- The previous definition ran ~9 correlated subqueries per candidate:
-- technical_score and avg_score were the same subquery evaluated twice, the
-- package's assessment count was evaluated up to three times, and the
-- completed count twice. Two LATERAL aggregates now scan assessments and
-- candidate_progress once per candidate.
--
-- Output is unchanged: same columns, names, types and order (CREATE OR REPLACE
-- rejects any drift), same values. An aggregate LATERAL with no GROUP BY
-- always yields exactly one row, so counts stay 0 (never NULL) for candidates
-- with no progress, as before. The technical average keeps the old INNER JOIN
-- semantics: progress rows whose assessment no longer exists are excluded.
--
-- CREATE OR REPLACE keeps the existing grants and security_invoker option.
-- Idempotent. Rollback: supabase/rollbacks/20261204120000_candidate_overview_lateral_aggregates.down.sql
-- =============================================================================

create or replace view public.candidate_overview
with (security_invoker = on) as
select
    c.id,
    c.corporate_id,
    c.package_id,
    c.full_name,
    c.email,
    c.access_code,
    c.logged_in_at,
    c.created_at,
    pk.title as package_title,
    totals.total_assessments,
    progress.completed_assessments,
    progress.technical_score,
    progress.technical_score as avg_score,
    exists (
        select 1 from public.candidate_evaluations e
         where e.candidate_id = c.id
           and e.status in ('ok', 'held_for_review')
           and e.payload <> '{}'::jsonb
    ) as evaluated,
    case
        when totals.total_assessments > 0
         and progress.completed_assessments >= totals.total_assessments
        then progress.last_completed_at
        else null
    end as completed_at
from public.candidates c
join public.packages pk on pk.id = c.package_id
cross join lateral (
    select count(*) as total_assessments
      from public.assessments a
     where a.package_id = c.package_id
) totals
cross join lateral (
    select
        count(*) filter (where p.status = 'COMPLETED') as completed_assessments,
        round(
            avg(p.score) filter (
                where p.score is not null
                  and a.id is not null
                  and coalesce(a.module_kind, 'technical') = 'technical'
            ),
            1
        ) as technical_score,
        max(p.completed_at) filter (where p.status = 'COMPLETED') as last_completed_at
      from public.candidate_progress p
      left join public.assessments a on a.id = p.assessment_id
     where p.candidate_id = c.id
) progress
where c.deleted_at is null;

grant select on public.candidate_overview to authenticated, service_role;

-- Assessment History lists newest candidates first; the unfiltered ops list is
-- paginated on this order (see GET /admin/candidates).
create index if not exists idx_candidates_active_created_at
    on public.candidates (created_at desc, id desc)
    where deleted_at is null;
