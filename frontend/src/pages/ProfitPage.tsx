import { useState } from 'react';
import { PageContainer } from '@/components/common/PageContainer';
import { useDocumentTitle } from '@/hooks';
import { Button } from '@/components/ui/Button';
import {
  useProfitSummary,
  useWeeklyFinancials,
  useInvestmentSummary,
  InvestmentModal,
  InvestmentSummaryCards,
  BusinessGrowthCards,
  ContractualProfitCards,
  ProfitAuditModal,
  WeeklyFinancialTable,
  type ProfitAuditStatusFilter,
} from '@/features/profit';
import { TrendingUp, RefreshCw, AlertCircle } from 'lucide-react';
import { useLanguage } from '@/i18n';

export function ProfitPage() {
  const { t } = useLanguage();
  useDocumentTitle(`${t('profit.title')} | VEL Finance`);
  const [isRecordModalOpen, setIsRecordModalOpen] = useState(false);
  const [auditModalState, setAuditModalState] = useState<{
    isOpen: boolean;
    status: ProfitAuditStatusFilter;
    title?: string;
  }>({ isOpen: false, status: 'all' });

  const {
    data: profitSummary,
    isLoading: isLoadingProfit,
    isError: isProfitError,
    error: profitError,
    refetch: refetchProfit,
    isFetching: isFetchingProfit,
  } = useProfitSummary();

  const {
    data: weeklyFinancials,
    isLoading: isLoadingWeekly,
    refetch: refetchWeekly,
    isFetching: isFetchingWeekly,
  } = useWeeklyFinancials();

  const {
    data: investmentSummary,
    isLoading: isLoadingInvestments,
    refetch: refetchInvestments,
    isFetching: isFetchingInvestments,
  } = useInvestmentSummary();

  const isRefreshing = isFetchingProfit || isFetchingWeekly || isFetchingInvestments;
  const isLoading = isLoadingProfit || isLoadingInvestments;

  const handleRefreshAll = () => {
    refetchProfit();
    refetchWeekly();
    refetchInvestments();
  };

  if (isProfitError) {
    const message =
      (profitError as { message?: string })?.message ??
      'Unable to load profit summary. Please try again.';
    return (
      <PageContainer>
        <div className="flex flex-col items-center justify-center py-20 text-center gap-4">
          <AlertCircle className="h-12 w-12 text-error-500" aria-hidden="true" />
          <div>
            <p className="text-lg font-semibold text-secondary-900">
              Could not load profit analysis
            </p>
            <p className="mt-1 text-sm text-secondary-500">{message}</p>
          </div>
          <Button variant="secondary" onClick={handleRefreshAll}>
            {t('common.retry')}
          </Button>
        </div>
      </PageContainer>
    );
  }

  return (
    <PageContainer>
      {/* ── Page Header ─────────────────────────────────────────────────── */}
      <div className="mb-5 flex items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <TrendingUp className="h-5 w-5 text-primary-600" />
          <h1 className="text-[22px] sm:text-[26px] font-semibold tracking-tight text-secondary-900">
            {t('profit.title')}
          </h1>
        </div>

        <Button
          variant="ghost"
          size="sm"
          onClick={handleRefreshAll}
          disabled={isRefreshing}
          leftIcon={
            <RefreshCw
              className={`h-3.5 w-3.5 ${isRefreshing ? 'animate-spin text-primary-600' : ''}`}
            />
          }
        >
          {t('common.refresh')}
        </Button>
      </div>

      {isLoading ? (
        <div className="py-16 text-center text-sm text-secondary-500">
          {t('common.loading')}
        </div>
      ) : (
        <div className="space-y-6">
          {/* Section 1: Owner Capital & Investments */}
          <InvestmentSummaryCards
            summary={investmentSummary}
            onOpenRecordModal={() => setIsRecordModalOpen(true)}
          />

          {/* Section 2: Loan Economics, Contractual Profit & R10 Recovered Profit Audit */}
          <ContractualProfitCards
            summary={profitSummary}
            onOpenAudit={(status, title) =>
              setAuditModalState({ isOpen: true, status, title })
            }
          />

          {/* Section 3: Business Growth & Group Funding Sources */}
          <BusinessGrowthCards summary={profitSummary} />

          {/* Section 4: Weekly Financial Breakdown (Sunday-to-Saturday) */}
          <WeeklyFinancialTable
            breakdown={weeklyFinancials}
            isLoading={isLoadingWeekly}
          />
        </div>
      )}

      {/* Record Investment Modal */}
      <InvestmentModal
        isOpen={isRecordModalOpen}
        onClose={() => setIsRecordModalOpen(false)}
        onSuccess={handleRefreshAll}
      />

      {/* Lazy-Loaded Member-Wise Profit Audit Modal */}
      <ProfitAuditModal
        isOpen={auditModalState.isOpen}
        initialStatus={auditModalState.status}
        titleOverride={auditModalState.title}
        onClose={() => setAuditModalState((prev) => ({ ...prev, isOpen: false }))}
      />
    </PageContainer>
  );
}
