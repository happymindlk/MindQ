import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { useLocation, useNavigate, useParams } from 'react-router-dom';
import {
  Building2,
  CalendarClock,
  ChevronDown,
  Download,
  Package,
  Pencil,
  RotateCcw,
  Search,
  Trash2,
  Users,
} from 'lucide-react';
import Input from '../../components/ui/Input';
import EmptyState from '../../components/ui/EmptyState';
import PageHeader from '../../components/ui/PageHeader';
import InviteCandidateForm from '../../components/InviteCandidateForm';
import Badge from '../../components/ui/Badge';
import Button from '../../components/ui/Button';
import { useQueryParam } from '../../hooks/use-query-param';
import Modal from '../../components/ui/Modal';
import { SkeletonRows } from '../../components/ui/Skeleton';
import { useToast } from '../../components/ui/useToast';
import { adminApi, maskEmail } from '../../lib/adminApi';
import { cachedQuery } from '../../lib/query-cache';
import { formatDate } from '../../lib/format-date';
import DeadlineLabel from '../../features/package-schedule/deadline-label';
import ModuleProgressList from '../../features/candidate-progress/module-progress-list';
import { completionLabel } from '../../lib/completion-labels';
import ExtendDeadlineModal from '../../features/package-schedule/extend-deadline-modal';
import { CORPORATES_QUERY_KEY } from './corporates/use-corporates';
import { PACKAGES_QUERY_KEY } from './corporates/use-corporate-packages';
import {
  PIPELINE_BADGE_VARIANT,
  PIPELINE_LABEL,
  packageLifecycleStatus,
  pipelineStatus,
} from '../../lib/pipeline-status';
import { friendlyErrorMessage } from '../../lib/friendly-error';

/**
 * Group a flat package list by corporate_id for accordion rows.
 *
 * @param {Array<{ corporate_id?: string }>} rows
 * @returns {Record<string, unknown[]>}
 */
function groupPackagesByCorporate(rows) {
  /** @type {Record<string, unknown[]>} */
  const grouped = {};
  (rows || []).forEach((pkg) => {
    const corpId = pkg.corporate_id;
    if (!corpId) return;
    if (!grouped[corpId]) grouped[corpId] = [];
    grouped[corpId].push(pkg);
  });
  return grouped;
}

function AccordionPanel({ open, children }) {
  return (
    <div
      className={`grid transition-[grid-template-rows] duration-300 ease-out ${
        open ? 'grid-rows-[1fr]' : 'grid-rows-[0fr]'
      }`}
    >
      <div className="overflow-hidden min-h-0">{children}</div>
    </div>
  );
}

function StatusBadge({ status }) {
  const variant = PIPELINE_BADGE_VARIANT[status] || 'pending';
  return (
    <Badge variant={variant} showDot={status === 'completed'}>
      {PIPELINE_LABEL[status] || status}
    </Badge>
  );
}

function HrInviteInline({ companyId, invitedEmail, onInvited }) {
  const [email, setEmail] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  const submit = async (event) => {
    event.preventDefault();
    event.stopPropagation();
    const trimmed = email.trim();
    if (!trimmed) {
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const result = await adminApi.inviteHr(companyId, trimmed);
      onInvited?.(result.email || trimmed);
      setEmail('');
    } catch (err) {
      setError(friendlyErrorMessage(err, 'Invite failed'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
      <div className="flex flex-wrap items-center gap-2 min-w-0">
        <span className="text-xs font-medium text-slate-600 dark:text-slate-300">HR access</span>
        {invitedEmail ? (
          <Badge variant="success" className="text-2xs max-w-full">
            <span className="truncate">{invitedEmail}</span>
          </Badge>
        ) : (
          <span className="text-xs text-slate-500 dark:text-slate-400">Not invited yet</span>
        )}
      </div>
      <div className="flex flex-col gap-1 sm:items-end">
      <form onSubmit={submit} className="flex items-center gap-1.5">
        <input
          type="email"
          required
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          placeholder="hr@company.com"
          aria-label="HR invite email"
          className="h-8 min-w-0 flex-1 sm:flex-none sm:w-56 rounded-md bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 text-slate-900 dark:text-slate-100 placeholder:text-slate-400 text-xs px-2 focus:outline-none focus-visible:ring-2 focus-visible:ring-primary/50"
        />
        <Button
          type="submit"
          size="sm"
          variant="secondary"
          disabled={busy}
          isLoading={busy}
        >
          Send Access
        </Button>
      </form>
      {error && <p className="text-2xs text-rose-600 dark:text-rose-400 sm:max-w-[260px] sm:text-right">{error}</p>}
      </div>
    </div>
  );
}

export default function AssessmentHistory() {
  const { companyId, packageId } = useParams();
  const navigate = useNavigate();
  const location = useLocation();
  const { toast } = useToast();
  const [companies, setCompanies] = useState([]);
  const [packagesByCompany, setPackagesByCompany] = useState({});
  const [candidatesByPackage, setCandidatesByPackage] = useState({});
  const [expandedCompanies, setExpandedCompanies] = useState(() => new Set());
  const [expandedPackages, setExpandedPackages] = useState(() => new Set());
  const [loadingCompanies, setLoadingCompanies] = useState(true);
  const [packagesLoaded, setPackagesLoaded] = useState(false);
  const [loadingPackages, setLoadingPackages] = useState({});
  const [loadingCandidates, setLoadingCandidates] = useState({});
  const [error, setError] = useState(null);
  const [search, setSearch] = useQueryParam('q');
  const [hrEmails, setHrEmails] = useState({});
  const [downloadingId, setDownloadingId] = useState(null);
  const [expandedCandidates, setExpandedCandidates] = useState(() => new Set());
  const toggleCandidateDetails = useCallback((id) => {
    setExpandedCandidates((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);
  const [deadlineTarget, setDeadlineTarget] = useState(null);
  const [resetTarget, setResetTarget] = useState(null);
  const [isResetting, setIsResetting] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState(null);
  const [isDeleting, setIsDeleting] = useState(false);

  const onDeadlineSaved = useCallback((updated) => {
    setPackagesByCompany((prev) => {
      const next = {};
      Object.entries(prev).forEach(([corp, pkgs]) => {
        next[corp] = pkgs.map((p) =>
          p.id === updated.id
            ? { ...p, open_time: updated.open_time, close_time: updated.close_time }
            : p,
        );
      });
      return next;
    });
    setDeadlineTarget(null);
  }, []);

  const loadHistoryLists = useCallback(async () => {
    setLoadingCompanies(true);
    setError(null);
    try {
      // Corporates + packages are independent — fire together; both share Layout cache.
      const [corpResult, pkgResult] = await Promise.allSettled([
        cachedQuery(CORPORATES_QUERY_KEY, () => adminApi.listCorporates()),
        cachedQuery(PACKAGES_QUERY_KEY, () => adminApi.getPackages()),
      ]);

      if (corpResult.status === 'fulfilled') {
        const rows = corpResult.value || [];
        setCompanies(rows);
        const seeded = {};
        rows.forEach((c) => {
          if (c.contact_email) seeded[c.id] = c.contact_email;
        });
        setHrEmails((prev) => ({ ...seeded, ...prev }));
      } else {
        throw corpResult.reason;
      }

      if (pkgResult.status === 'fulfilled') {
        setPackagesByCompany(groupPackagesByCorporate(pkgResult.value || []));
        setPackagesLoaded(true);
      } else {
        setError(pkgResult.reason?.message || 'Failed to load assessment suites');
      }
    } catch (err) {
      setError(friendlyErrorMessage(err, 'Failed to load history'));
    } finally {
      setLoadingCompanies(false);
    }
  }, []);

  const ensurePackagesForCompany = useCallback(
    async (corpId) => {
      if (packagesLoaded || loadingPackages[corpId]) return;
      setLoadingPackages((prev) => ({ ...prev, [corpId]: true }));
      try {
        const pkgRows = await cachedQuery(PACKAGES_QUERY_KEY, () => adminApi.getPackages());
        setPackagesByCompany(groupPackagesByCorporate(pkgRows || []));
        setPackagesLoaded(true);
      } catch (err) {
        setError(friendlyErrorMessage(err, 'Failed to load assessment suites'));
      } finally {
        setLoadingPackages((prev) => ({ ...prev, [corpId]: false }));
      }
    },
    [packagesLoaded, loadingPackages],
  );

  const loadCandidates = useCallback(async (pkgId) => {
    setLoadingCandidates((prev) => ({ ...prev, [pkgId]: true }));
    try {
      const cand = await adminApi.getCandidates(pkgId);
      setCandidatesByPackage((prev) => ({ ...prev, [pkgId]: cand || [] }));
    } catch (err) {
      setError(friendlyErrorMessage(err, 'Failed to load candidates'));
    } finally {
      setLoadingCandidates((prev) => ({ ...prev, [pkgId]: false }));
    }
  }, []);

  useEffect(() => {
    void loadHistoryLists();
  }, [loadHistoryLists]);

  useEffect(() => {
    if (!companyId) return;
    setExpandedCompanies((prev) => new Set(prev).add(companyId));
    void ensurePackagesForCompany(companyId);
  }, [companyId, ensurePackagesForCompany]);

  useEffect(() => {
    if (!packageId || !companyId) return;
    setExpandedPackages((prev) => new Set(prev).add(packageId));
    if (!candidatesByPackage[packageId] && !loadingCandidates[packageId]) {
      loadCandidates(packageId);
    }
  }, [packageId, companyId, candidatesByPackage, loadingCandidates, loadCandidates]);

  const q = search.trim().toLowerCase();

  const filteredCompanies = useMemo(() => {
    if (!q) return companies;
    return companies.filter(
      (c) => c.name.toLowerCase().includes(q) || (c.slug || '').includes(q),
    );
  }, [companies, q]);

  // Route params drive the drill-down; carry `?q=` along so search survives it.
  const goTo = (pathname) => navigate({ pathname, search: location.search });

  const toggleCompany = (corpId) => {
    const isOpen = expandedCompanies.has(corpId);
    setExpandedCompanies((prev) => {
      const next = new Set(prev);
      if (isOpen) next.delete(corpId);
      else next.add(corpId);
      return next;
    });
    if (isOpen) {
      goTo('/admin/history');
    } else {
      goTo(`/admin/history/${corpId}`);
      void ensurePackagesForCompany(corpId);
    }
  };

  const togglePackage = (corpId, pkgId) => {
    const isOpen = expandedPackages.has(pkgId);
    setExpandedPackages((prev) => {
      const next = new Set(prev);
      if (isOpen) next.delete(pkgId);
      else next.add(pkgId);
      return next;
    });
    if (isOpen) {
      goTo(`/admin/history/${corpId}`);
    } else {
      goTo(`/admin/history/${corpId}/${pkgId}`);
      if (!candidatesByPackage[pkgId]) loadCandidates(pkgId);
    }
  };

  const onDownloadReport = async (candidateId) => {
    setDownloadingId(candidateId);
    setError(null);
    try {
      await adminApi.downloadReport(candidateId);
    } catch (err) {
      setError(friendlyErrorMessage(err, 'Failed to download report'));
    } finally {
      setDownloadingId(null);
    }
  };

  const confirmResetAssessment = useCallback(async () => {
    if (!resetTarget) return;
    setIsResetting(true);
    try {
      await adminApi.resetCandidateAssessment(resetTarget.id);
      toast({
        variant: 'success',
        title: 'Assessment reset successfully. The candidate can now retake the test.',
      });
      const pkgId = resetTarget.package_id;
      setResetTarget(null);
      if (pkgId) await loadCandidates(pkgId);
    } catch (err) {
      toast({
        variant: 'error',
        title: 'Reset failed',
        description: friendlyErrorMessage(err, 'Failed to reset assessment'),
      });
    } finally {
      setIsResetting(false);
    }
  }, [resetTarget, toast, loadCandidates]);

  const confirmSoftDeleteCandidate = useCallback(async () => {
    if (!deleteTarget) return;
    setIsDeleting(true);
    try {
      await adminApi.softDeleteCandidate(deleteTarget.id);
      toast({
        variant: 'success',
        title: 'Candidate deleted',
        description: `${deleteTarget.full_name || 'Candidate'} was removed from active lists.`,
      });
      const pkgId = deleteTarget.package_id;
      setDeleteTarget(null);
      if (pkgId) await loadCandidates(pkgId);
    } catch (err) {
      toast({
        variant: 'error',
        title: 'Delete failed',
        description: friendlyErrorMessage(err, 'Failed to delete candidate'),
      });
    } finally {
      setIsDeleting(false);
    }
  }, [deleteTarget, toast, loadCandidates]);

  return (
    <div className="space-y-4">
      <PageHeader
        title="Assessment History"
        actions={
          <Input
            icon={Search}
            placeholder="Search companies"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="w-40 sm:w-56"
            aria-label="Search history"
          />
        }
      />

      {error && (
        <div className="rounded-lg border border-rose-500/30 px-3 py-2 text-sm text-rose-600 dark:text-rose-400">
          {error}
        </div>
      )}

      {loadingCompanies && <SkeletonRows rows={6} />}

      {!loadingCompanies && filteredCompanies.length === 0 && (
        q ? (
          <EmptyState
            icon={Building2}
            title={`No results for "${search.trim()}"`}
            description="No company, suite, or candidate matches this search. Check the spelling or try a shorter term."
            actionLabel="Clear search"
            onAction={() => setSearch('')}
          />
        ) : (
          <EmptyState
            icon={Building2}
            title="No companies yet"
            description="Companies appear here once a corporate account is created from the dashboard."
            actionLabel="Go to dashboard"
            onAction={() => navigate('/admin/dashboard')}
          />
        )
      )}

      {!loadingCompanies && filteredCompanies.length > 0 && (
        <ul className="rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 divide-y divide-slate-200 dark:divide-slate-800 overflow-hidden">
          {filteredCompanies.map((corp) => {
            const corpOpen = expandedCompanies.has(corp.id);
            const pkgs = packagesByCompany[corp.id] || [];
            const filteredPkgs = q
              ? pkgs.filter((p) => p.title.toLowerCase().includes(q))
              : pkgs;
            const hrEmail = hrEmails[corp.id] || corp.contact_email || null;

            return (
              <li key={corp.id}>
                <div className="flex items-center gap-3 px-4 py-3 hover:bg-slate-50 dark:hover:bg-slate-800/60 transition-colors">
                  <button
                    type="button"
                    onClick={() => toggleCompany(corp.id)}
                    className="flex-1 flex items-center gap-3 text-left min-w-0"
                    aria-expanded={corpOpen}
                  >
                    <ChevronDown
                      className={`w-4 h-4 text-slate-500 dark:text-slate-400 shrink-0 transition-transform duration-200 ${
                        corpOpen ? 'rotate-0' : '-rotate-90'
                      }`}
                    />
                    <div className="flex-1 min-w-0">
                      <p className="text-sm font-medium text-slate-900 dark:text-slate-100 truncate">
                        {corp.name}
                      </p>
                      <p className="text-2xs font-mono text-slate-500 dark:text-slate-400 mt-0.5">
                        {corp.slug}
                      </p>
                    </div>
                    <span className="text-xs text-slate-500 dark:text-slate-400 tabular-nums shrink-0 hidden sm:inline">
                      {corp.package_count ?? 0} active pkgs
                    </span>
                  </button>
                </div>

                <AccordionPanel open={corpOpen}>
                  <div className="bg-slate-50 dark:bg-slate-950/60 border-t border-slate-200 dark:border-slate-800">
                    <div className="px-4 py-3 border-b border-slate-200 dark:border-slate-800">
                      <HrInviteInline
                        companyId={corp.id}
                        invitedEmail={hrEmail}
                        onInvited={(email) =>
                          setHrEmails((prev) => ({ ...prev, [corp.id]: email }))
                        }
                      />
                    </div>
                    {loadingPackages[corp.id] && (
                      <div className="px-4 py-3">
                        <SkeletonRows rows={3} />
                      </div>
                    )}
                    {!loadingPackages[corp.id] && filteredPkgs.length === 0 && (
                      <EmptyState
                        icon={Package}
                        title="No assessment suites"
                        className="py-8"
                        actionLabel="Suite Builder"
                        onAction={() => navigate('/admin/packages/create')}
                      />
                    )}
                    {filteredPkgs.map((pkg) => {
                      const pkgOpen = expandedPackages.has(pkg.id);
                      const lifecycle = packageLifecycleStatus(pkg.status, pkg.is_active);
                      const cands = candidatesByPackage[pkg.id] || [];
                      const filteredCands = q
                        ? cands.filter(
                            (c) =>
                              (c.full_name || '').toLowerCase().includes(q) ||
                              (c.email || '').toLowerCase().includes(q),
                          )
                        : cands;
                      const isDraft = lifecycle === 'draft';

                      return (
                        <div key={pkg.id} className="border-b border-slate-200 dark:border-slate-800 last:border-b-0">
                          <div className="flex items-center gap-2 pl-4 sm:pl-8 pr-4 py-2.5 hover:bg-slate-100/70 dark:hover:bg-slate-900/80 transition-colors">
                            <button
                              type="button"
                              onClick={() => togglePackage(corp.id, pkg.id)}
                              className="flex-1 flex items-center gap-3 text-left min-w-0"
                              aria-expanded={pkgOpen}
                            >
                              <ChevronDown
                                className={`w-3.5 h-3.5 text-slate-500 dark:text-slate-400 shrink-0 transition-transform duration-200 ${
                                  pkgOpen ? 'rotate-0' : '-rotate-90'
                                }`}
                              />
                              <div className="flex-1 min-w-0">
                                <p className="text-sm text-slate-900 dark:text-slate-100 truncate">
                                  {pkg.title}
                                </p>
                                {pkg.target_role && (
                                  <p className="text-2xs text-slate-500 dark:text-slate-400 mt-0.5 truncate">
                                    {pkg.target_role}
                                  </p>
                                )}
                                <DeadlineLabel closeTime={pkg.close_time} className="mt-0.5" />
                              </div>
                              <StatusBadge status={lifecycle} />
                              <span className="text-xs text-slate-500 dark:text-slate-400 tabular-nums w-16 text-right shrink-0">
                                {pkg.candidate_count ?? 0} cand.
                              </span>
                            </button>
                            {isDraft && (
                              <button
                                type="button"
                                aria-label="Edit Draft"
                                title="Edit Draft"
                                onClick={() => navigate(`/admin/packages/edit/${pkg.id}`)}
                                className="p-1.5 rounded text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-100 hover:bg-slate-100 dark:hover:bg-slate-800"
                              >
                                <Pencil className="w-3.5 h-3.5" />
                              </button>
                            )}
                            {lifecycle === 'locked' && (
                              <button
                                type="button"
                                aria-label={`Extend deadline for ${pkg.title}`}
                                title="Extend deadline"
                                onClick={() => setDeadlineTarget(pkg)}
                                className="inline-flex items-center gap-1.5 h-8 px-2.5 rounded-md text-xs font-medium text-slate-600 dark:text-slate-300 border border-slate-200 dark:border-slate-800 hover:text-slate-900 dark:hover:text-slate-100 hover:bg-slate-100 dark:hover:bg-slate-800 focus:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                              >
                                <CalendarClock className="w-3.5 h-3.5" aria-hidden="true" />
                                <span className="hidden sm:inline">Extend deadline</span>
                              </button>
                            )}
                          </div>

                          <AccordionPanel open={pkgOpen}>
                            <div className="px-4 pb-3 md:pl-14">
                              <div className="flex sm:justify-end mb-2">
                                <InviteCandidateForm
                                  packageId={pkg.id}
                                  corporateId={corp.id}
                                  compact
                                  onInvited={() => loadCandidates(pkg.id)}
                                />
                              </div>
                              {loadingCandidates[pkg.id] && <SkeletonRows rows={3} />}
                              {!loadingCandidates[pkg.id] && filteredCands.length === 0 && (
                                <EmptyState
                                  icon={Users}
                                  title={q ? 'No matching candidates' : 'No candidates yet'}
                                  description={
                                    q
                                      ? 'No candidate in this suite matches the current search.'
                                      : 'Use the invite form above to add the first candidate to this suite.'
                                  }
                                  className="py-6"
                                />
                              )}
                              {!loadingCandidates[pkg.id] && filteredCands.length > 0 && (
                                <ul className="border-t border-slate-200 dark:border-slate-800 divide-y divide-slate-200 dark:divide-slate-800">
                                  {(() => {
                                    const showScore = filteredCands.some(
                                      (c) => (c.technical_score ?? c.avg_score) != null,
                                    );
                                    const gridCols = showScore
                                      ? 'md:grid-cols-[1.4fr_0.8fr_0.5fr_0.5fr_0.7fr_0.4fr]'
                                      : 'md:grid-cols-[1.4fr_0.8fr_0.5fr_0.7fr_0.4fr]';
                                    return (
                                      <>
                                  <li className={`hidden md:grid ${gridCols} gap-2 px-3 py-1.5 text-2xs uppercase tracking-wider text-slate-500 dark:text-slate-400`}>
                                    <span>Name / Email</span>
                                    <span>Progress</span>
                                    {showScore && <span>Score</span>}
                                    <span>Status</span>
                                    <span>Completed</span>
                                    <span className="text-right">Report</span>
                                  </li>
                                  {filteredCands.map((cand) => {
                                    const status = pipelineStatus(cand);
                                    const score =
                                      cand.technical_score ?? cand.avg_score;
                                    const canDownload =
                                      status === 'completed' || Boolean(cand.report_available);
                                    const modules = cand.assessments ?? [];
                                    const detailsOpen = expandedCandidates.has(cand.id);
                                    const detailsId = `history-modules-${cand.id}`;
                                    return (
                                      <li key={cand.id}>
                                        <div className={`grid grid-cols-[minmax(0,1fr)_auto] gap-x-2 gap-y-1.5 md:gap-2 ${gridCols} px-3 py-2.5 md:py-2 hover:bg-slate-100/70 dark:hover:bg-slate-900/80 transition-colors`}>
                                          <button
                                            type="button"
                                            onClick={() =>
                                              navigate(`/admin/candidates/${cand.id}/report`)
                                            }
                                            className="min-w-0 text-left"
                                          >
                                            <span className="block text-sm text-slate-900 dark:text-slate-100 truncate">
                                              {cand.full_name}
                                            </span>
                                            <span className="block text-xs text-slate-500 dark:text-slate-400 truncate">
                                              {maskEmail(cand.email)}
                                            </span>
                                          </button>
                                          <div className="col-span-2 flex flex-wrap items-center gap-x-4 gap-y-1 md:contents">
                                          <span className="text-xs text-slate-500 dark:text-slate-400 tabular-nums self-center">
                                            <span className="md:hidden">Progress </span>
                                            {cand.completed_assessments}/
                                            {cand.total_assessments}
                                          </span>
                                          {showScore && (
                                            <span className="text-xs text-slate-900 dark:text-slate-100 tabular-nums self-center">
                                              <span className="md:hidden text-slate-500 dark:text-slate-400">Score </span>
                                              {score != null ? `${score}%` : '-'}
                                            </span>
                                          )}
                                          <span className="self-center flex flex-col items-start gap-1">
                                            <StatusBadge status={status} />
                                            {status === 'incomplete' && (
                                              <span className="text-2xs text-slate-500 dark:text-slate-400">
                                                {completionLabel(cand)}
                                              </span>
                                            )}
                                            {modules.length > 0 && (
                                              <button
                                                type="button"
                                                onClick={() => toggleCandidateDetails(cand.id)}
                                                aria-expanded={detailsOpen}
                                                aria-controls={detailsId}
                                                className="inline-flex items-center gap-1 text-2xs font-medium text-indigo-600 dark:text-indigo-400 hover:underline"
                                              >
                                                <ChevronDown
                                                  aria-hidden="true"
                                                  className={`w-3 h-3 transition-transform ${detailsOpen ? '' : '-rotate-90'}`}
                                                />
                                                {detailsOpen ? 'Hide details' : 'Details'}
                                              </button>
                                            )}
                                          </span>
                                          <span className="text-xs text-slate-500 dark:text-slate-400 self-center">
                                            <span className="md:hidden">Completed </span>
                                            {formatDate(cand.completed_at)}
                                          </span>
                                          </div>
                                          <span className="col-start-2 row-start-1 md:col-start-auto md:row-start-auto self-center flex justify-end gap-0.5">
                                            {canDownload && (
                                              <button
                                                type="button"
                                                title="Download Report"
                                                aria-label="Download Report"
                                                disabled={downloadingId === cand.id}
                                                onClick={() => onDownloadReport(cand.id)}
                                                className="p-1.5 rounded text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-100 hover:bg-slate-100 dark:hover:bg-slate-800 disabled:opacity-40"
                                              >
                                                <Download className="w-3.5 h-3.5" />
                                              </button>
                                            )}
                                            {status !== 'pending' && (
                                              <button
                                                type="button"
                                                title="Reset Assessment"
                                                aria-label={`Reset assessment for ${cand.full_name}`}
                                                onClick={() =>
                                                  setResetTarget({
                                                    id: cand.id,
                                                    full_name: cand.full_name,
                                                    package_id: pkg.id,
                                                  })
                                                }
                                                className="p-1.5 rounded text-slate-500 dark:text-slate-400 hover:text-rose-600 dark:hover:text-rose-400 hover:bg-rose-500/10 disabled:opacity-40"
                                              >
                                                <RotateCcw className="w-3.5 h-3.5" />
                                              </button>
                                            )}
                                            <button
                                              type="button"
                                              title="Delete candidate"
                                              aria-label={`Delete ${cand.full_name}`}
                                              onClick={() =>
                                                setDeleteTarget({
                                                  id: cand.id,
                                                  full_name: cand.full_name,
                                                  package_id: pkg.id,
                                                })
                                              }
                                              className="p-1.5 rounded text-slate-500 dark:text-slate-400 hover:text-rose-600 dark:hover:text-rose-400 hover:bg-rose-500/10"
                                            >
                                              <Trash2 className="w-3.5 h-3.5" aria-hidden="true" />
                                            </button>
                                          </span>
                                        </div>
                                        {detailsOpen && (
                                          <div id={detailsId} className="px-3 pb-3">
                                            <ModuleProgressList modules={modules} />
                                          </div>
                                        )}
                                      </li>
                                    );
                                  })}
                                      </>
                                    );
                                  })()}
                                </ul>
                              )}
                            </div>
                          </AccordionPanel>
                        </div>
                      );
                    })}
                  </div>
                </AccordionPanel>
              </li>
            );
          })}
        </ul>
      )}

      <ExtendDeadlineModal
        isOpen={deadlineTarget !== null}
        onClose={() => setDeadlineTarget(null)}
        pkg={deadlineTarget}
        onSaved={onDeadlineSaved}
      />

      <Modal
        isOpen={resetTarget !== null}
        onClose={() => !isResetting && setResetTarget(null)}
        title="Reset Assessment?"
        actions={
          <>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              onClick={() => setResetTarget(null)}
              disabled={isResetting}
            >
              Cancel
            </Button>
            <Button
              type="button"
              variant="danger"
              size="sm"
              isLoading={isResetting}
              onClick={confirmResetAssessment}
            >
              Confirm Reset
            </Button>
          </>
        }
      >
        <p className="text-sm text-neutral-600 dark:text-neutral-300">
          This will permanently clear all recorded answers, timers, and evaluations for{' '}
          <span className="font-semibold text-foreground">
            {resetTarget?.full_name || 'this candidate'}
          </span>
          , allowing them to restart from the beginning. This action cannot be undone.
        </p>
      </Modal>

      <Modal
        isOpen={deleteTarget !== null}
        onClose={() => !isDeleting && setDeleteTarget(null)}
        title="Delete candidate?"
        actions={
          <>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              onClick={() => setDeleteTarget(null)}
              disabled={isDeleting}
            >
              Cancel
            </Button>
            <Button
              type="button"
              variant="danger"
              size="sm"
              isLoading={isDeleting}
              onClick={confirmSoftDeleteCandidate}
            >
              Confirm Delete
            </Button>
          </>
        }
      >
        <p className="text-sm text-neutral-600 dark:text-neutral-300">
          Are you sure you want to delete{' '}
          <span className="font-semibold text-foreground">
            {deleteTarget?.full_name || 'this candidate'}
          </span>
          ? They will be removed from active lists and exports. Historical records are preserved.
        </p>
      </Modal>
    </div>
  );
}
