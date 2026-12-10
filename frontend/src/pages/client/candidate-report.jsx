import React, { useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { ArrowLeft, Download, FileText } from 'lucide-react';
import Button from '../../components/ui/Button';
import EmptyState from '../../components/ui/EmptyState';
import PageHeader from '../../components/ui/PageHeader';
import { SkeletonRows } from '../../components/ui/Skeleton';
import { useToast } from '../../components/ui/useToast';
import { clientApi } from '../../lib/clientApi';
import MindQReport from '../../features/mindq-report/mindq-report';
import { REPORT_TITLE } from '../../features/mindq-report/report-copy';
import { reportDownloadToast } from '../../features/mindq-report/report-download-toast';
import { useReportData } from '../../features/mindq-report/use-report-data';
import { friendlyErrorMessage } from '../../lib/friendly-error';
import { usePageTitle } from '../../hooks/use-page-title';
import { peekQuery, setQuery } from '../../lib/query-cache';
import { CLIENT_DASHBOARD_KEY } from './use-client-dashboard';

/** Keep the cached dashboard for instant paint, but revalidate on next view. */
function invalidateDashboard() {
  const cached = peekQuery(CLIENT_DASHBOARD_KEY);
  if (cached !== undefined) setQuery(CLIENT_DASHBOARD_KEY, cached, { fresh: false });
}

export default function ClientCandidateReport() {
  const { candidateId } = useParams();
  const navigate = useNavigate();
  const { toast } = useToast();
  const {
    data,
    error,
    loading,
    retry,
    narrativeLoading,
    narrativeStatus,
    synthesisCapped,
    retryNarrative,
    retryingNarrative,
    retryNarrativeError,
  } = useReportData(candidateId, clientApi.getReportData, {
    retryReport: clientApi.retryReport,
    // The dashboard's View Report button should light up without a refresh.
    onReady: invalidateDashboard,
  });
  const [downloading, setDownloading] = useState(false);
  usePageTitle(data?.candidate_full_name);

  const onDownload = async () => {
    if (!data) return;
    setDownloading(true);
    try {
      toast(reportDownloadToast(await clientApi.downloadReport(candidateId)));
    } catch (err) {
      toast({
        title: 'Download failed',
        description: friendlyErrorMessage(err, 'Could not generate the PDF.'),
        variant: 'error',
      });
    } finally {
      setDownloading(false);
    }
  };

  return (
    <div className="space-y-4">
      <div className="print:hidden">
        <PageHeader
          title={data?.candidate_full_name || REPORT_TITLE}
          description={data ? `${REPORT_TITLE} · ${data.target_role || data.company_name}` : undefined}
          actions={
            <div className="flex items-center gap-2">
              <Button variant="ghost" size="sm" onClick={() => navigate('/client/dashboard')}>
                <ArrowLeft className="h-3.5 w-3.5" />
                Dashboard
              </Button>
              <Button size="sm" onClick={onDownload} isLoading={downloading} disabled={!data}>
                {!downloading && <Download className="h-3.5 w-3.5" />}
                Download PDF
              </Button>
            </div>
          }
        />
      </div>

      {loading && <SkeletonRows rows={8} />}

      {!loading && error && (
        <EmptyState
          icon={FileText}
          title={synthesisCapped ? 'Report generation failed' : 'Report unavailable'}
          description={error}
          actionLabel={synthesisCapped ? undefined : 'Retry'}
          onAction={synthesisCapped ? undefined : retry}
        />
      )}

      {!loading && !error && data && (
        <div className="overflow-x-auto py-2 print:overflow-visible print:p-0">
          <div className="mx-auto w-full max-w-[210mm] rounded-sm bg-white px-[15mm] py-6 font-['Poppins'] shadow-lg ring-1 ring-black/5 print:max-w-none print:px-0 print:py-0 print:shadow-none print:ring-0">
            <MindQReport
              data={data}
              narrativeLoading={narrativeLoading}
              narrativeStatus={narrativeStatus}
              synthesisCapped={synthesisCapped}
              onRetryNarrative={retryNarrative}
              retryingNarrative={retryingNarrative}
              retryNarrativeError={retryNarrativeError}
            />
          </div>
        </div>
      )}
    </div>
  );
}
