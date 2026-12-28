/**
 * VEL Finance — Executive Business Dashboard (Option A — Cobalt)
 * ================================================================
 * Focused digital-banking overview matching the approved Cobalt reference:
 * - No large heading/description or redundant refresh button
 * - Available Cash hero as the single focal point (opens CashDrawer)
 * - Collections shortcut immediately beneath hero on mobile (top-right on desktop)
 * - Compact Active Groups / Active Members strip (navigates to Groups / Members)
 * - Today's Expenses (Asia/Kolkata, excludes lender repayments; never assumes ₹0 when stale)
 *   + Record Expense action
 * - Profit & Loan Risk shortcuts
 * - No duplicate Today's Collection metric on Dashboard
 */
import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { PageContainer } from '@/components/common/PageContainer';
import { useDocumentTitle } from '@/hooks';
import { Button } from '@/components/ui/Button';
import { Toast } from '@/components/ui/Toast';
import { TOAST_DURATION_MS } from '@/constants/app';
import { ROUTES } from '@/constants';
import { formatCurrency, getIstToday, getMsUntilNextIstMidnight } from '@/utils/format';
import {
  useDashboard,
  DASHBOARD_QUERY_KEY,
  DashboardSkeleton,
  CashDrawer,
} from '@/features/dashboard';
import {
  ExpenseDrawer,
  AddExpenseModal,
  EXPENSES_SUMMARY_QUERY_KEY,
} from '@/features/expenses';
import { useLanguage } from '@/i18n';
import {
  Wallet,
  Receipt,
  Plus,
  TrendingUp,
  ShieldAlert,
  ChevronRight,
  ArrowRight,
  AlertCircle,
  RefreshCw,
  Calendar,
} from 'lucide-react';

interface ToastState {
  message: string;
  description?: string;
}

function formatHeaderDate(isoDate: string, isTa: boolean): string {
  const parts = isoDate.split('-').map(Number);
  if (parts.length !== 3 || parts.some(Number.isNaN)) return isoDate;
  const [y, m, d] = parts;
  return new Date(y, m - 1, d).toLocaleDateString(isTa ? 'ta-IN' : 'en-IN', {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
  });
}

function getBusinessWeekNumber(isoDate: string): number | null {
  const parts = isoDate.split('-').map(Number);
  if (parts.length !== 3 || parts.some(Number.isNaN)) return null;
  const [y, m, d] = parts;
  const startUtc = Date.UTC(2026, 7, 9); // BUSINESS_START_DATE: 2026-08-09 (Sunday)
  const targetUtc = Date.UTC(y, m - 1, d);
  const diffDays = Math.floor((targetUtc - startUtc) / 86_400_000);
  if (diffDays < 0) return null;
  return Math.floor(diffDays / 7) + 1;
}

export function DashboardPage() {
  const { t, language } = useLanguage();
  const isTa = language === 'ta';
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  useDocumentTitle(`${t('nav.dashboard')} | VEL Finance`);

  // Track Asia/Kolkata business date so overnight open tabs roll over at 00:00 IST with zero polling
  const [istBusinessDate, setIstBusinessDate] = useState<string>(() => getIstToday());

  useEffect(() => {
    const syncIstDate = () => {
      const currentIst = getIstToday();
      setIstBusinessDate((prev) => {
        if (prev !== currentIst) {
          queryClient.invalidateQueries({ queryKey: DASHBOARD_QUERY_KEY });
          queryClient.invalidateQueries({ queryKey: EXPENSES_SUMMARY_QUERY_KEY });
          return currentIst;
        }
        return prev;
      });
    };

    const timer = window.setTimeout(syncIstDate, getMsUntilNextIstMidnight());
    const onVisibility = () => {
      if (document.visibilityState === 'visible') {
        syncIstDate();
      }
    };
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [istBusinessDate, queryClient]);

  const [successToast, setSuccessToast] = useState<ToastState | null>(null);
  const [isCashDrawerOpen, setIsCashDrawerOpen] = useState(false);
  const [isExpenseDrawerOpen, setIsExpenseDrawerOpen] = useState(false);
  const [isAddExpenseModalOpen, setIsAddExpenseModalOpen] = useState(false);

  const {
    data: dashboardData,
    isLoading: isLoadingDashboard,
    isError: isDashboardError,
    error: dashboardError,
    refetch: refetchDashboard,
    isFetching: isFetchingDashboard,
  } = useDashboard();

  // Never assume ₹0 across midnight IST: show refreshing or error/retry until fresh IST response arrives
  const hasTodaysExpenseField = dashboardData?.todays_operating_expenses != null;
  const isStaleExpenseDate = Boolean(
    dashboardData &&
      (!dashboardData.business_date ||
        dashboardData.business_date !== istBusinessDate ||
        !hasTodaysExpenseField),
  );
  const isExpenseRefreshFailed = isStaleExpenseDate && isDashboardError && !isFetchingDashboard;
  const isExpenseRefreshing = isStaleExpenseDate && !isExpenseRefreshFailed;
  const todaysOperatingExpenses = hasTodaysExpenseField
    ? Number(dashboardData.todays_operating_expenses)
    : 0;

  // Error State (when no cached data exists)
  if (isDashboardError && !dashboardData) {
    const message =
      (dashboardError as { message?: string })?.message ??
      (isTa ? 'தரவை ஏற்ற முடியவில்லை. மீண்டும் முயற்சிக்கவும்.' : 'Unable to load dashboard. Please try again.');
    return (
      <PageContainer>
        <div className="flex flex-col items-center justify-center py-20 text-center gap-4">
          <AlertCircle className="h-10 w-10 text-error-500" aria-hidden="true" />
          <div>
            <p className="text-base font-semibold text-secondary-900">
              {isTa ? 'முகப்பை ஏற்ற முடியவில்லை' : 'Could not load dashboard'}
            </p>
            <p className="mt-1 text-sm text-secondary-500">{message}</p>
          </div>
          <Button variant="outline" onClick={() => refetchDashboard()}>
            <RefreshCw className="h-4 w-4 mr-2" />
            {t('common.retry')}
          </Button>
        </div>
      </PageContainer>
    );
  }

  // Loading Skeleton
  if (isLoadingDashboard && !dashboardData) {
    return (
      <PageContainer>
        <DashboardSkeleton />
      </PageContainer>
    );
  }

  const businessWeek = getBusinessWeekNumber(istBusinessDate);
  const dateLabel = formatHeaderDate(istBusinessDate, isTa);

  return (
    <PageContainer className="max-w-[1160px] py-4 sm:py-6">
      {successToast && (
        <Toast
          message={successToast.message}
          description={successToast.description}
          variant="success"
          duration={TOAST_DURATION_MS}
          onClose={() => setSuccessToast(null)}
        />
      )}

      {/* Compact Date / Week Meta Row (no oversized heading or refresh button) */}
      <div className="mb-3 sm:mb-4 flex items-center justify-between text-[12px] text-secondary-500">
        <span className="inline-flex items-center gap-1.5 font-medium">
          <Calendar className="h-3.5 w-3.5 text-secondary-400" aria-hidden="true" />
          <strong className="font-semibold text-secondary-900">{dateLabel}</strong>
          {businessWeek != null && (
            <>
              <span aria-hidden="true">·</span>
              <span>{isTa ? `வாரம் ${businessWeek}` : `Week ${businessWeek}`}</span>
            </>
          )}
        </span>
      </div>

      {/* Cobalt Ledger Grid: Mobile vertical priority / Desktop 2-column balanced */}
      <div className="grid grid-cols-1 lg:grid-cols-[minmax(0,1.45fr)_minmax(0,1fr)] gap-3 sm:gap-4 items-stretch">
        {/* 1. Available Cash Hero (Primary Focal Point) */}
        <section
          aria-label={t('dashboard.availableCash')}
          className="cobalt-hero rounded-[20px] p-5 sm:p-6 flex flex-col justify-between min-h-[172px] sm:min-h-[212px] lg:row-span-2"
        >
          <div>
            <div className="flex items-center justify-between gap-3">
              <span className="text-[11px] font-semibold uppercase tracking-[0.12em] text-[#DCE7FF]">
                {t('dashboard.availableCash')}
              </span>
              <span className="h-9 w-9 rounded-[10px] bg-white/10 border border-white/25 flex items-center justify-center text-[#ECF3FF] flex-shrink-0">
                <Wallet className="h-[18px] w-[18px]" aria-hidden="true" />
              </span>
            </div>

            <div
              id="stat-available-cash"
              className="mt-2.5 sm:mt-3 text-[36px] min-[360px]:text-[40px] sm:text-[48px] font-semibold leading-[1.1] tracking-[-0.03em] text-white font-mono truncate"
            >
              {formatCurrency(Number(dashboardData?.available_cash ?? 0))}
            </div>

            <p className="mt-2 inline-flex items-center gap-1.5 text-[12px] font-medium text-[#DCE7FF]">
              <span className="h-1.5 w-1.5 rounded-full bg-[#ECF3FF]" aria-hidden="true" />
              <span>{isTa ? 'கையிருப்பு ரொக்கம்' : 'Cash in hand'}</span>
            </p>
          </div>

          <button
            type="button"
            onClick={() => setIsCashDrawerOpen(true)}
            className="mt-4 pt-3 border-t border-white/25 w-full flex items-center justify-between text-[13px] font-semibold text-[#ECF3FF] hover:text-white transition-colors min-h-[40px]"
          >
            <span>{isTa ? 'கையிருப்பு விவரம்' : 'Cash breakdown'}</span>
            <ArrowRight className="h-4 w-4" aria-hidden="true" />
          </button>
        </section>

        {/* 2. Collections Primary Shortcut (immediately under hero on mobile) */}
        <button
          type="button"
          onClick={() => navigate(ROUTES.COLLECTIONS)}
          className="w-full flex items-center gap-3 rounded-[14px] bg-primary-600 hover:bg-primary-700 active:bg-primary-800 text-white px-4 py-3.5 sm:px-5 sm:py-4 min-h-[60px] sm:min-h-[72px] shadow-[var(--shadow-sm)] transition-colors text-left"
        >
          <span className="h-10 w-10 rounded-[10px] bg-white/15 border border-white/20 flex items-center justify-center flex-shrink-0">
            <Receipt className="h-5 w-5" aria-hidden="true" />
          </span>
          <span className="text-[16px] sm:text-[17px] font-semibold tracking-tight flex-1 min-w-0 truncate">
            {t('nav.collections')}
          </span>
          <ChevronRight className="h-5 w-5 flex-shrink-0 opacity-90" aria-hidden="true" />
        </button>

        {/* 3. Today's Expenses + Record Expense Panel (on desktop sits under Collections; mobile below Stats) */}
        <section
          id="stat-expenses"
          aria-label={t('dashboard.todaysExpenses')}
          className="order-4 lg:order-none bg-surface border border-border rounded-[15px] px-4 shadow-[var(--shadow-xs)] flex flex-col justify-center"
        >
          <button
            type="button"
            onClick={
              isExpenseRefreshFailed
                ? () => refetchDashboard()
                : isExpenseRefreshing
                ? undefined
                : () => setIsExpenseDrawerOpen(true)
            }
            disabled={isExpenseRefreshing}
            className="flex items-center gap-3 py-3 border-b border-border min-h-[60px] text-left hover:bg-secondary-50/50 -mx-4 px-4 w-[calc(100%+2rem)] rounded-t-[15px] transition-colors disabled:opacity-80"
          >
            <span
              className={`h-9 w-9 rounded-[9px] border flex items-center justify-center flex-shrink-0 ${
                isExpenseRefreshFailed
                  ? 'bg-warning-50 border-warning-100 text-warning-700'
                  : 'bg-primary-50 border-border text-primary-700'
              }`}
            >
              {isExpenseRefreshFailed ? (
                <AlertCircle className="h-[18px] w-[18px]" aria-hidden="true" />
              ) : isExpenseRefreshing ? (
                <RefreshCw className="h-[18px] w-[18px] animate-spin" aria-hidden="true" />
              ) : (
                <Receipt className="h-[18px] w-[18px]" aria-hidden="true" />
              )}
            </span>
            <div className="min-w-0 flex-1">
              <span className="text-[13px] sm:text-[13.5px] font-semibold text-secondary-900 block leading-tight">
                {t('dashboard.todaysExpenses') || "Today's Expenses"}
              </span>
              {isStaleExpenseDate && (
                <span
                  className={`text-[11px] block truncate ${
                    isExpenseRefreshFailed ? 'text-warning-700 font-medium' : 'text-secondary-500'
                  }`}
                >
                  {isExpenseRefreshFailed
                    ? (t('dashboard.expensesRefreshFailed') || 'Refresh failed • Click to retry')
                    : (t('dashboard.expensesRefreshing') || "Refreshing today's expenses…")}
                </span>
              )}
            </div>
            <span className="text-[16px] sm:text-[17px] font-semibold font-mono text-secondary-900 flex-shrink-0">
              {isStaleExpenseDate ? '—' : formatCurrency(todaysOperatingExpenses)}
            </span>
            <ChevronRight className="h-4 w-4 text-primary-700 flex-shrink-0" aria-hidden="true" />
          </button>

          <button
            type="button"
            onClick={() => setIsAddExpenseModalOpen(true)}
            className="flex items-center gap-3 py-3 min-h-[58px] text-left hover:bg-secondary-50/50 -mx-4 px-4 w-[calc(100%+2rem)] rounded-b-[15px] transition-colors"
          >
            <span className="h-9 w-9 rounded-[9px] bg-primary-50 border border-border flex items-center justify-center text-primary-700 flex-shrink-0">
              <Plus className="h-[18px] w-[18px]" aria-hidden="true" />
            </span>
            <span className="text-[13.5px] font-semibold text-secondary-900 flex-1 truncate">
              {t('expenses.addExpense') || 'Record expense'}
            </span>
            <ChevronRight className="h-4 w-4 text-primary-700 flex-shrink-0" aria-hidden="true" />
          </button>
        </section>

        {/* 4. Compact Active Groups & Active Members Strip */}
        <section
          id="stat-active-overview"
          aria-label="Active portfolio counts"
          className="order-3 lg:order-none bg-surface border border-border rounded-[15px] px-4 grid grid-cols-2 shadow-[var(--shadow-xs)]"
        >
          <button
            type="button"
            onClick={() => navigate(ROUTES.GROUPS)}
            className="flex items-center justify-between gap-2 py-4 pr-3 text-left min-h-[86px] hover:opacity-80 transition-opacity"
          >
            <div className="min-w-0">
              <span className="text-[11px] sm:text-[11.5px] font-medium text-secondary-500 block leading-tight">
                {t('dashboard.activeGroups')}
              </span>
              <span className="mt-1.5 text-[26px] sm:text-[32px] font-semibold leading-none text-secondary-900 font-mono block">
                {dashboardData?.active_groups ?? 0}
              </span>
            </div>
            <ChevronRight className="h-4 w-4 text-primary-700 flex-shrink-0" aria-hidden="true" />
          </button>

          <button
            type="button"
            onClick={() => navigate(ROUTES.MEMBERS)}
            className="flex items-center justify-between gap-2 py-4 pl-3 sm:pl-4 border-l border-border text-left min-h-[86px] hover:opacity-80 transition-opacity"
          >
            <div className="min-w-0">
              <span className="text-[11px] sm:text-[11.5px] font-medium text-secondary-500 block leading-tight">
                {isTa ? 'செயலில் உறுப்பினர்கள்' : 'Active members'}
              </span>
              <span className="mt-1.5 text-[26px] sm:text-[32px] font-semibold leading-none text-secondary-900 font-mono block">
                {dashboardData?.active_members ?? 0}
              </span>
            </div>
            <ChevronRight className="h-4 w-4 text-primary-700 flex-shrink-0" aria-hidden="true" />
          </button>
        </section>

        {/* 5. Essential Insights Shortcuts: Profit & Loan Risk */}
        <section
          aria-label="Business insights"
          className="order-5 lg:order-none bg-surface border border-border rounded-[15px] px-3 sm:px-4 grid grid-cols-2 lg:grid-cols-1 shadow-[var(--shadow-xs)]"
        >
          <button
            type="button"
            onClick={() => navigate(ROUTES.PROFIT)}
            className="flex items-center gap-2 sm:gap-3 py-3 pr-2 lg:pr-0 lg:border-b lg:border-border min-h-[54px] text-left hover:opacity-80 transition-opacity min-w-0"
          >
            <span className="h-8 w-8 rounded-[8px] bg-primary-50 border border-border flex items-center justify-center text-primary-700 flex-shrink-0">
              <TrendingUp className="h-4 w-4" aria-hidden="true" />
            </span>
            <span className="text-[12px] sm:text-[13.5px] font-semibold text-secondary-900 flex-1 leading-tight">
              {t('nav.profit')}
            </span>
            <ChevronRight className="h-4 w-4 text-primary-700 flex-shrink-0" aria-hidden="true" />
          </button>

          <button
            type="button"
            onClick={() => navigate(ROUTES.LOAN_RISK)}
            className="flex items-center gap-2 sm:gap-3 py-3 pl-2.5 lg:pl-0 border-l border-border lg:border-l-0 min-h-[54px] text-left hover:opacity-80 transition-opacity min-w-0"
          >
            <span className="h-8 w-8 rounded-[8px] bg-primary-50 border border-border flex items-center justify-center text-primary-700 flex-shrink-0">
              <ShieldAlert className="h-4 w-4" aria-hidden="true" />
            </span>
            <span className="text-[12px] sm:text-[13.5px] font-semibold text-secondary-900 flex-1 leading-tight">
              {t('nav.loanRisk')}
            </span>
            <ChevronRight className="h-4 w-4 text-primary-700 flex-shrink-0" aria-hidden="true" />
          </button>
        </section>
      </div>

      {/* Available Cash Slide-over Ledger */}
      <CashDrawer
        open={isCashDrawerOpen}
        onClose={() => setIsCashDrawerOpen(false)}
        summary={dashboardData}
        onOpenExpenses={() => {
          setIsCashDrawerOpen(false);
          setIsExpenseDrawerOpen(true);
        }}
        onAddExpense={() => {
          setIsAddExpenseModalOpen(true);
        }}
      />

      {/* Business Expenses Drawer */}
      <ExpenseDrawer
        open={isExpenseDrawerOpen}
        onClose={() => setIsExpenseDrawerOpen(false)}
        onExpenseAdded={(amt, note) => {
          setSuccessToast({
            message: t('expenses.addExpense') || 'Expense Recorded',
            description: `${note} • -${formatCurrency(amt)}`,
          });
          refetchDashboard();
        }}
      />

      {/* Add Expense Modal */}
      {isAddExpenseModalOpen && (
        <AddExpenseModal
          isOpen={isAddExpenseModalOpen}
          onClose={() => setIsAddExpenseModalOpen(false)}
          onSuccess={(amt, note) => {
            setSuccessToast({
              message: t('expenses.addExpense') || 'Expense Recorded',
              description: `${note} • -${formatCurrency(amt)}`,
            });
            refetchDashboard();
          }}
        />
      )}
    </PageContainer>
  );
}

export default DashboardPage;
