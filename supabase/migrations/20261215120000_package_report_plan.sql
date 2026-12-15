-- MindQ report v6: the client's plan for a package decides the report tier.
-- Plan A = Essentials report (one assessment per category); Plans B and C =
-- Full report. Existing packages default to Plan B so they keep the full report.
alter table public.packages
    add column if not exists report_plan text not null default 'B';

alter table public.packages
    drop constraint if exists packages_report_plan_check;
alter table public.packages
    add constraint packages_report_plan_check check (report_plan in ('A', 'B', 'C'));

-- Recreate package_overview so p.* includes the new column (definition
-- otherwise unchanged from 20261113150000_candidate_soft_delete.sql).
drop view if exists public.package_overview;

create view public.package_overview
    with (security_invoker = on) as
select
    p.*,
    corp.name as corporate_name,
    corp.slug as corporate_slug,
    (select count(*)
       from public.candidates c
      where c.package_id = p.id
        and c.deleted_at is null) as candidate_count
from public.packages p
join public.corporates corp on corp.id = p.corporate_id;

grant select on public.package_overview to authenticated, service_role;
