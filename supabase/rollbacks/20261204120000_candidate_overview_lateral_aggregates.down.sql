-- Rollback for migrations/20261204120000_candidate_overview_lateral_aggregates.sql
-- NOT applied by `supabase db push` (lives outside migrations/). Run manually:
--   psql "$DATABASE_URL" -f supabase/rollbacks/20261204120000_candidate_overview_lateral_aggregates.down.sql
-- then delete the version row:
--   delete from supabase_migrations.schema_migrations where version = '20261204120000';
-- Idempotent. Non-destructive: restores the previous view body and drops the index.

drop index if exists public.idx_candidates_active_created_at;

-- Previous definition, from migrations/20261116103404_candidate_evaluation_held_for_review.sql.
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
    (select count(*) from public.assessments a where a.package_id = c.package_id) as total_assessments,
    (select count(*) from public.candidate_progress p
        where p.candidate_id = c.id and p.status = 'COMPLETED') as completed_assessments,
    (select round(avg(p.score), 1)
       from public.candidate_progress p
       join public.assessments a on a.id = p.assessment_id
      where p.candidate_id = c.id
        and p.score is not null
        and coalesce(a.module_kind, 'technical') = 'technical') as technical_score,
    (select round(avg(p.score), 1)
       from public.candidate_progress p
       join public.assessments a on a.id = p.assessment_id
      where p.candidate_id = c.id
        and p.score is not null
        and coalesce(a.module_kind, 'technical') = 'technical') as avg_score,
    exists (
        select 1 from public.candidate_evaluations e
         where e.candidate_id = c.id
           and e.status in ('ok', 'held_for_review')
           and e.payload <> '{}'::jsonb
    ) as evaluated,
    case
        when (select count(*) from public.assessments a where a.package_id = c.package_id) > 0
         and (select count(*) from public.candidate_progress p
                where p.candidate_id = c.id and p.status = 'COMPLETED')
             >= (select count(*) from public.assessments a where a.package_id = c.package_id)
        then (
            select max(p.completed_at)
              from public.candidate_progress p
             where p.candidate_id = c.id
               and p.status = 'COMPLETED'
        )
        else null
    end as completed_at
from public.candidates c
join public.packages pk on pk.id = c.package_id
where c.deleted_at is null;

grant select on public.candidate_overview to authenticated, service_role;
