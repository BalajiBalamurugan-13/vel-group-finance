/**
 * VEL Finance — Available Cash Drawer
 * ====================================
 * Exact server-reconciled cash breakdown slide-over.
 * All figures come directly from DashboardSummary (Python Decimal) with zero
 * hardcoded or back-solved financial fallbacks.
 *
 * When a dated opening cash checkpoint is active:
 *   Available Cash =
 *     Opening Cash Balance (checkpoint date)
 *     + Customer Collections (>= checkpoint date)
 *     + Additional Investments (>= checkpoint date)
 *     - Loan Disbursements (>= checkpoint date, excluding checkpoint-excluded IDs)
 *     - Operating Expenses (>= checkpoint date)
 *     - Lender Repayments (>= checkpoint date)
 *
 * Otherwise (legacy cumulative mode before checkpoint is configured):
 *   Available Cash =
 *     Total Collections + Total Investments
 *     - Total Loan Disbursements - Operating Expenses - Lender Repayments
 *     + Legacy Migration Offset (if non-zero)
 */
import { useState, useEffect } from 'react';
import { createPortal } from 'react-dom';
import { useNavigate } from 'react-router-dom';
import {
  X,
  Wallet,
  TrendingUp,
  TrendingDown,
  Receipt,
  Plus,
  ChevronRight,
  ChevronDown,
  CheckCircle2,
  ArrowUpRight,
  AlertCircle,
  Loader2,
  RefreshCw,
} from 'lucide-react';
import { Button } from '@/components/ui/Button';
import { formatCurrency } from '@/utils/format';
import { useLanguage } from '@/i18n';
import { useCashDisbursements } from '../hooks/useDashboard';
import type { DashboardSummary, DisbursementAuditItem } from '../types';

interface CashDrawerProps {
  open: boolean;
  onClose: () => void;
  summary?: DashboardSummary;
  onOpenExpenses?: () => void;
  onAddExpense?: () => void;
}

function formatCheckpointDate(isoDate?: string | null): string {
  if (!isoDate) return '';
  const parts = isoDate.slice(0, 10).split('-').map(Number);
  if (parts.length !== 3 || parts.some(Number.isNaN)) return isoDate;
  const [y, m, d] = parts;
  return new Date(y, m - 1, d).toLocaleDateString('en-IN', {
    day: 'numeric',
    month: 'short',
    year: 'numeric',
  });
}

export function CashDrawer({
  open,
  onClose,
  summary,
  onOpenExpenses,
  onAddExpense,
}: CashDrawerProps) {
  const { t, language } = useLanguage();
  const navigate = useNavigate();
  const [showLoansDetail, setShowLoansDetail] = useState(false);
  const [showExcludedLoans, setShowExcludedLoans] = useState(false);

  // Lazy-load itemized loan disbursements ONLY when drawer is open and row is expanded
  const {
    data: disbursementsData,
    isLoading: isLoadingDisbursements,
    isError: isDisbursementsError,
    refetch: refetchDisbursements,
  } = useCashDisbursements(Boolean(open && showLoansDetail));

  useEffect(() => {
    if (!open) {
      setShowLoansDetail(false);
      setShowExcludedLoans(false);
    }
  }, [open]);

  if (!open || !summary) return null;

  const isCheckpointActive = Boolean(summary.is_opening_cash_active);
  const availableCash = Number(summary.available_cash ?? 0);

  // Authoritative server-calculated values (zero hardcoded fallbacks)
  const openingCashBalance = isCheckpointActive
    ? Number(summary.opening_cash_balance ?? 0)
    : 0;
  const openingDateLabel = formatCheckpointDate(summary.opening_cash_date);
  const excludedLoanCount = summary.excluded_loan_tx_count ?? 0;
  const excludedLoanAmount = Number(summary.excluded_loan_tx_amount ?? 0);

  const collectionsIn = Number(
    isCheckpointActive
      ? (summary.period_collections ?? 0)
      : (summary.total_collection ?? 0)
  );
  const collectionsCount = summary.period_collections_count ?? 0;

  const investmentsIn = Number(
    isCheckpointActive
      ? (summary.period_investments ?? 0)
      : (summary.total_investment ?? 0)
  );
  const investmentsCount = summary.period_investments_count ?? 0;

  const disbursementsOut = Number(
    isCheckpointActive
      ? (summary.period_disbursements ?? 0)
      : (summary.total_disbursement ?? 0)
  );
  const loanPrincipal = Number(
    isCheckpointActive
      ? (summary.period_loan_principal ?? 0)
      : (summary.total_loan_amount ?? 0)
  );
  const noteCost = Number(
    isCheckpointActive
      ? (summary.period_note_cost ?? 0)
      : (summary.total_note_cost ?? 0)
  );
  const disbursementCount = summary.period_disbursement_count ?? 0;

  const operatingExpensesOut = Number(
    isCheckpointActive
      ? (summary.period_operating_expenses ?? 0)
      : (summary.operating_expenses_total ?? summary.total_expenses ?? 0)
  );
  const operatingExpensesCount = summary.period_operating_expenses_count ?? 0;

  const lenderRepaymentsOut = Number(
    isCheckpointActive
      ? (summary.period_lender_repayments ?? 0)
      : (summary.lender_repayments_total ?? 0)
  );
  const lenderRepaymentsCount = summary.period_lender_repayments_count ?? 0;

  const legacyMigrationOffset = !isCheckpointActive
    ? Number(summary.migration_offset ?? 0)
    : 0;

  const todayStr = new Date().toLocaleDateString('en-IN', {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
    year: 'numeric',
  });

  return createPortal(
    <div
      className="fixed inset-0 z-modal flex justify-end bg-secondary-900/60 backdrop-blur-xs animate-in fade-in duration-200"
      role="dialog"
      aria-modal="true"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="w-full max-w-md bg-surface h-full shadow-2xl border-l border-border flex flex-col overflow-hidden animate-in slide-in-from-right duration-200">
        {/* Header */}
        <div className="flex items-center justify-between px-5 py-4 border-b border-border bg-surface flex-shrink-0">
          <div className="flex items-center gap-2.5">
            <div className="h-9 w-9 rounded-xl bg-primary-50 border border-primary-200/60 flex items-center justify-center text-primary-600">
              <Wallet className="h-5 w-5" />
            </div>
            <div>
              <h2 className="text-base font-bold text-secondary-900">
                {t('dashboard.availableCash') || 'Available Cash'}
              </h2>
              <p className="text-xs text-secondary-500 mt-0.5">
                {isCheckpointActive
                  ? `${language === 'ta' ? 'தொடக்க தேதி' : 'Since'} ${openingDateLabel} • ${todayStr}`
                  : `${t('dashboard.weeklyCashFlow') || 'Cash Ledger'} • ${todayStr}`}
              </p>
            </div>
          </div>
          <button
            onClick={onClose}
            className="rounded-lg p-2 text-secondary-400 hover:bg-secondary-100 hover:text-secondary-600 transition-colors"
            aria-label="Close drawer"
          >
            <X className="w-5 h-5" />
          </button>
        </div>

        {/* Available Cash Main Hero Card */}
        <div className="p-5 overflow-y-auto space-y-4 flex-1">
          <div className="cobalt-hero rounded-[18px] p-5">
            <p className="text-[11px] uppercase tracking-[0.12em] text-[#DCE7FF] font-semibold">
              {t('dashboard.currentAvailableCash') || 'Current Available Cash'}
            </p>
            <div className="text-3xl sm:text-4xl font-semibold font-mono text-white mt-2 tracking-tight">
              {formatCurrency(availableCash)}
            </div>
            <p className="text-[11px] text-[#DCE7FF]/85 mt-1.5">
              {isCheckpointActive
                ? 'Opening Cash + Collections + Investments − Loans − Operating Expenses − Lender Repayments'
                : 'Collections + Investments − Loans − Operating Expenses − Lender Repayments'}
            </p>
          </div>

          {/* Quick Action Buttons */}
          <div className="grid grid-cols-2 gap-2.5">
            <Button
              size="sm"
              variant="outline"
              onClick={() => {
                onClose();
                navigate('/profit');
              }}
              className="text-xs justify-center"
              leftIcon={<Plus className="h-3.5 w-3.5 text-primary-600" />}
            >
              {t('dashboard.addInvestment') || 'Add Investment'}
            </Button>

            <Button
              size="sm"
              variant="outline"
              onClick={() => {
                if (onAddExpense) {
                  onAddExpense();
                } else if (onOpenExpenses) {
                  onOpenExpenses();
                }
              }}
              className="text-xs justify-center text-error-700 border-error-200 hover:bg-error-50"
              leftIcon={<Receipt className="h-3.5 w-3.5 text-error-600" />}
            >
              {t('expenses.addExpense') || 'Record Expense'}
            </Button>
          </div>

          {/* Reconciled Cash Flow Breakdown Rows */}
          <div className="space-y-2.5 text-xs">
            {/* 1. Opening Cash Balance (Checkpoint Mode) */}
            {isCheckpointActive && (
              <div className="bg-primary-50/40 border border-primary-200 rounded-xl p-3.5 flex items-center justify-between shadow-2xs">
                <div className="flex items-center gap-2.5 min-w-0 pr-2">
                  <div className="h-8 w-8 rounded-lg bg-primary-100 border border-primary-200 flex items-center justify-center flex-shrink-0 text-primary-700">
                    <Wallet className="h-4 w-4" />
                  </div>
                  <div className="min-w-0">
                    <p className="font-semibold text-secondary-900 truncate">
                      {language === 'ta'
                        ? `தொடக்க இருப்பு ரொக்கம் (${openingDateLabel})`
                        : `Opening Cash Balance (${openingDateLabel})`}
                    </p>
                    <p className="text-[11px] text-secondary-500">
                      {excludedLoanCount > 0
                        ? `Confirmed count (incl. ${excludedLoanCount} pre-counted loans: ${formatCurrency(excludedLoanAmount)})`
                        : 'Confirmed physical cash in hand checkpoint'}
                    </p>
                  </div>
                </div>
                <span className="font-bold font-mono text-primary-700 text-sm flex-shrink-0">
                  {formatCurrency(openingCashBalance)}
                </span>
              </div>
            )}

            {/* 2. + Customer Collections */}
            <div className="bg-surface border border-border rounded-xl p-3.5 flex items-center justify-between shadow-2xs">
              <div className="flex items-center gap-2.5 min-w-0 pr-2">
                <div className="h-8 w-8 rounded-lg bg-emerald-50 border border-emerald-200 flex items-center justify-center flex-shrink-0 text-emerald-600">
                  <TrendingUp className="h-4 w-4" />
                </div>
                <div className="min-w-0">
                  <p className="font-semibold text-secondary-900 truncate">
                    + {language === 'ta' ? 'வாடிக்கையாளர் வசூல்' : 'Customer Collections'}
                  </p>
                  <p className="text-[11px] text-secondary-500">
                    {isCheckpointActive
                      ? `${collectionsCount} paid ${collectionsCount === 1 ? 'receipt' : 'receipts'} since ${openingDateLabel}`
                      : 'All paid customer installment collections'}
                  </p>
                </div>
              </div>
              <span className="font-bold font-mono text-emerald-600 text-sm flex-shrink-0">
                +{formatCurrency(collectionsIn)}
              </span>
            </div>

            {/* 3. + Additional Investments */}
            <div className="bg-surface border border-border rounded-xl p-3.5 flex items-center justify-between shadow-2xs">
              <div className="flex items-center gap-2.5 min-w-0 pr-2">
                <div className="h-8 w-8 rounded-lg bg-emerald-50 border border-emerald-200 flex items-center justify-center flex-shrink-0 text-emerald-600">
                  <Plus className="h-4 w-4" />
                </div>
                <div className="min-w-0">
                  <p className="font-semibold text-secondary-900 truncate">
                    + {t('dashboard.additionalOwnerCash') || 'Additional Investments'}
                  </p>
                  <p className="text-[11px] text-secondary-500">
                    {isCheckpointActive
                      ? `${investmentsCount} ${investmentsCount === 1 ? 'investment' : 'investments'} since ${openingDateLabel}`
                      : 'All owner capital investments'}
                  </p>
                </div>
              </div>
              <span className="font-bold font-mono text-emerald-600 text-sm flex-shrink-0">
                +{formatCurrency(investmentsIn)}
              </span>
            </div>

            {/* 4. - Loan Disbursements (clickable expandable audit breakdown) */}
            <button
              type="button"
              onClick={() => setShowLoansDetail((prev) => !prev)}
              aria-expanded={showLoansDetail}
              aria-controls="cashdrawer-disbursements-panel"
              className="w-full text-left bg-surface border border-border rounded-xl p-3.5 flex items-center justify-between shadow-2xs cursor-pointer hover:border-error-200 hover:bg-error-50/20 transition-all group focus:outline-none focus:ring-2 focus:ring-primary-500/40"
            >
              <div className="flex items-center gap-2.5 min-w-0 pr-2">
                <div className="h-8 w-8 rounded-lg bg-error-50 border border-error-200 flex items-center justify-center flex-shrink-0 text-error-600">
                  <TrendingDown className="h-4 w-4" />
                </div>
                <div className="min-w-0">
                  <p className="font-semibold text-secondary-900 truncate">
                    - {t('dashboard.newLoansGiven') || 'Loan Disbursements'}
                  </p>
                  <p className="text-[11px] text-secondary-500">
                    {disbursementCount} {disbursementCount === 1 ? 'loan' : 'loans'}
                    {isCheckpointActive ? ` since ${openingDateLabel}` : ''}
                    {' • '}
                    <span className="underline decoration-dotted">
                      {showLoansDetail
                        ? (language === 'ta' ? 'மறைக்க' : 'Hide details')
                        : (language === 'ta' ? 'விவரம் காண' : 'View details')}
                    </span>
                  </p>
                </div>
              </div>
              <div className="flex items-center gap-1.5 flex-shrink-0">
                <span className="font-bold font-mono text-error-600 text-sm">
                  -{formatCurrency(disbursementsOut)}
                </span>
                {showLoansDetail ? (
                  <ChevronDown className="h-4 w-4 text-secondary-400" />
                ) : (
                  <ChevronRight className="h-4 w-4 text-secondary-400 group-hover:translate-x-0.5 transition-transform" />
                )}
              </div>
            </button>

            {/* Expanded Server-Calculated Disbursement Audit Panel */}
            {showLoansDetail && (
              <div
                id="cashdrawer-disbursements-panel"
                className="bg-secondary-50/80 rounded-xl p-3 border border-border space-y-2.5 animate-in fade-in duration-150"
              >
                {/* Exact Gross vs Note Cost vs Net Cash Summary */}
                <div className="space-y-1">
                  <p className="text-[11px] font-semibold text-secondary-700 uppercase tracking-wider">
                    {language === 'ta'
                      ? `கடன் வழங்கல் விவரம் (${disbursementCount})`
                      : `Disbursement Breakdown (${disbursementCount} ${disbursementCount === 1 ? 'Loan' : 'Loans'})`}
                  </p>
                  <div className="flex justify-between text-secondary-600 text-[11px] pt-1">
                    <span>{language === 'ta' ? 'மொத்த கடன் தொகை:' : 'Gross Principal Issued:'}</span>
                    <span className="font-mono">{formatCurrency(loanPrincipal)}</span>
                  </div>
                  <div className="flex justify-between text-secondary-600 text-[11px]">
                    <span>{language === 'ta' ? 'குறிப்புக் கட்டணம்:' : 'Upfront Note Cost Deducted:'}</span>
                    <span className="font-mono text-success-700">-{formatCurrency(noteCost)}</span>
                  </div>
                  <div className="flex justify-between text-secondary-900 font-semibold text-[11px] pt-1 border-t border-border">
                    <span>{language === 'ta' ? 'வழங்கப்பட்ட நிகர ரொக்கம்:' : 'Net Cash Handed Out:'}</span>
                    <span className="font-mono text-error-700">-{formatCurrency(disbursementsOut)}</span>
                  </div>
                </div>

                {/* Itemized Transaction Audit List */}
                <div className="pt-2 border-t border-border/80 space-y-2">
                  {isLoadingDisbursements ? (
                    <div className="flex items-center justify-center gap-2 py-4 text-secondary-500 text-[11px]">
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      <span>{language === 'ta' ? 'விவரங்கள் ஏற்றப்படுகிறது...' : 'Loading disbursements...'}</span>
                    </div>
                  ) : isDisbursementsError ? (
                    <div className="rounded-lg bg-error-50 border border-error-200 p-2.5 flex items-center justify-between gap-2 text-[11px] text-error-700">
                      <span className="flex items-center gap-1.5">
                        <AlertCircle className="h-3.5 w-3.5 flex-shrink-0" />
                        {language === 'ta' ? 'விவரங்களை ஏற்ற முடியவில்லை' : 'Could not load loan details.'}
                      </span>
                      <button
                        type="button"
                        onClick={() => refetchDisbursements()}
                        className="inline-flex items-center gap-1 font-semibold underline flex-shrink-0"
                      >
                        <RefreshCw className="h-3 w-3" />
                        {language === 'ta' ? 'மீண்டும்' : 'Retry'}
                      </button>
                    </div>
                  ) : !disbursementsData || disbursementsData.items.length === 0 ? (
                    <div className="rounded-lg bg-surface border border-dashed border-border py-4 px-3 text-center">
                      <p className="text-[11px] font-medium text-secondary-600">
                        {isCheckpointActive
                          ? (language === 'ta'
                              ? `${openingDateLabel} முதல் புதிய கடன் எதுவும் வழங்கப்படவில்லை.`
                              : `No new loans deducted since ${openingDateLabel}.`)
                          : (language === 'ta'
                              ? 'கடன் வழங்கல் பதிவுகள் இல்லை.'
                              : 'No loan disbursements recorded.')}
                      </p>
                      <p className="text-[10px] text-secondary-400 mt-0.5">
                        {language === 'ta'
                          ? 'நிகரக் கழித்தல்: ₹0'
                          : 'Cash deducted: ₹0'}
                      </p>
                    </div>
                  ) : (
                    <>
                      <div className="max-h-60 overflow-y-auto space-y-1.5 pr-0.5">
                        {disbursementsData.items.map((item: DisbursementAuditItem) => (
                          <div
                            key={item.id}
                            className="bg-surface border border-border rounded-lg p-2.5 space-y-1 shadow-2xs"
                          >
                            <div className="flex items-start justify-between gap-2">
                              <div className="min-w-0">
                                <p className="text-[11px] font-semibold text-secondary-900 truncate">
                                  {item.member_name || 'Member'}
                                  {item.member_code && (
                                    <span className="ml-1.5 font-mono text-[10px] font-medium px-1 py-0.2 rounded bg-secondary-100 text-secondary-600">
                                      {item.member_code}
                                    </span>
                                  )}
                                </p>
                                <p className="text-[10px] text-secondary-500 truncate mt-0.5">
                                  {item.group_name || 'Group'}
                                  {item.group_code ? ` (${item.group_code})` : ''}
                                  {item.round_number ? ` • R${item.round_number}` : ''}
                                  {item.cycle_number ? ` / C${item.cycle_number}` : ''}
                                </p>
                              </div>
                              <span className="font-bold font-mono text-error-600 text-[11px] flex-shrink-0">
                                -{formatCurrency(Number(item.cash_given))}
                              </span>
                            </div>
                            <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5 text-[10px] text-secondary-500 pt-1 border-t border-secondary-100">
                              <span>
                                {formatCheckpointDate(item.disbursement_date)}
                                {item.transaction_code ? ` • ${item.transaction_code}` : ''}
                              </span>
                              <span className="font-mono text-secondary-600">
                                Gross {formatCurrency(Number(item.loan_amount))} − Note {formatCurrency(Number(item.note_cost))}
                              </span>
                            </div>
                          </div>
                        ))}
                      </div>
                      <div className="flex items-center justify-between text-[10px] font-semibold text-secondary-700 pt-1 border-t border-border/70">
                        <span>
                          {language === 'ta'
                            ? `கணக்கிடப்பட்ட கூட்டுத்தொகை (${disbursementsData.count})`
                            : `Verified sum (${disbursementsData.count} ${disbursementsData.count === 1 ? 'loan' : 'loans'})`}
                        </span>
                        <span className="font-mono text-error-700">
                          -{formatCurrency(Number(disbursementsData.total_cash_given))}
                        </span>
                      </div>
                    </>
                  )}
                </div>

                {/* Separately labeled pre-counted / checkpoint-excluded loans (NOT deducted) */}
                {isCheckpointActive && disbursementsData && disbursementsData.excluded_count > 0 && (
                  <div className="pt-2 border-t border-dashed border-amber-300/80">
                    <button
                      type="button"
                      onClick={() => setShowExcludedLoans((prev) => !prev)}
                      aria-expanded={showExcludedLoans}
                      className="w-full flex items-center justify-between text-left text-[10px] font-semibold text-amber-900 bg-amber-50 border border-amber-200 rounded-lg px-2.5 py-2 hover:bg-amber-100/70 transition-colors"
                    >
                      <span className="min-w-0 pr-2">
                        {language === 'ta'
                          ? `தொடக்க இருப்பில் கணக்கிடப்பட்டவை (${disbursementsData.excluded_count}) — கழிக்கப்படவில்லை`
                          : `Pre-counted in opening cash (${disbursementsData.excluded_count}) — Not deducted`}
                      </span>
                      <span className="flex items-center gap-1 font-mono flex-shrink-0">
                        {formatCurrency(Number(disbursementsData.excluded_total_cash_given))}
                        {showExcludedLoans ? (
                          <ChevronDown className="h-3.5 w-3.5" />
                        ) : (
                          <ChevronRight className="h-3.5 w-3.5" />
                        )}
                      </span>
                    </button>

                    {showExcludedLoans && (
                      <div className="mt-1.5 max-h-48 overflow-y-auto space-y-1.5 pr-0.5">
                        <p className="text-[10px] text-amber-800 px-0.5">
                          {language === 'ta'
                            ? `இந்தக் கடன்கள் ${openingDateLabel} தொடக்க இருப்பு ${formatCurrency(openingCashBalance)}-இல் ஏற்கனவே கணக்கிடப்பட்டுள்ளன; மீண்டும் கழிக்கப்படவில்லை.`
                            : `Already reflected in the ${openingDateLabel} opening cash balance of ${formatCurrency(openingCashBalance)}. Excluded from cash deduction.`}
                        </p>
                        {disbursementsData.excluded_items.map((item: DisbursementAuditItem) => (
                          <div
                            key={item.id}
                            className="bg-amber-50/40 border border-amber-200/70 rounded-lg p-2 space-y-0.5"
                          >
                            <div className="flex items-start justify-between gap-2">
                              <div className="min-w-0">
                                <p className="text-[10px] font-semibold text-secondary-800 truncate">
                                  {item.member_name || 'Member'}
                                  {item.member_code ? ` (${item.member_code})` : ''}
                                </p>
                                <p className="text-[10px] text-secondary-500 truncate">
                                  {item.group_name || 'Group'}
                                  {item.group_code ? ` (${item.group_code})` : ''}
                                </p>
                              </div>
                              <span className="font-mono text-[10px] font-semibold text-amber-900 flex-shrink-0">
                                {formatCurrency(Number(item.cash_given))}
                              </span>
                            </div>
                            <div className="flex flex-wrap items-center justify-between gap-x-2 text-[9px] text-secondary-500">
                              <span>
                                {formatCheckpointDate(item.disbursement_date)}
                                {item.transaction_code ? ` • ${item.transaction_code}` : ''}
                              </span>
                              <span className="font-mono">
                                Gross {formatCurrency(Number(item.loan_amount))} − Note {formatCurrency(Number(item.note_cost))}
                              </span>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>
            )}

            {/* 5. - Operating Expenses (Clickable) */}
            <div
              onClick={() => {
                if (onOpenExpenses) onOpenExpenses();
              }}
              className="bg-surface border border-border rounded-xl p-3.5 flex items-center justify-between shadow-2xs cursor-pointer hover:border-error-200 hover:bg-error-50/20 transition-all group"
            >
              <div className="flex items-center gap-2.5 min-w-0 pr-2">
                <div className="h-8 w-8 rounded-lg bg-error-50 border border-error-200 flex items-center justify-center flex-shrink-0 text-error-600">
                  <Receipt className="h-4 w-4" />
                </div>
                <div className="min-w-0">
                  <p className="font-semibold text-secondary-900 truncate">
                    - {language === 'ta' ? 'வணிகச் செலவுகள்' : 'Operating Expenses'} ({operatingExpensesCount})
                  </p>
                  <p className="text-[11px] text-secondary-500">
                    {isCheckpointActive
                      ? `Operational expenses since ${openingDateLabel}`
                      : 'Operational expenses deducted'}
                  </p>
                </div>
              </div>
              <div className="flex items-center gap-1.5 flex-shrink-0">
                <span className="font-bold font-mono text-error-600 text-sm">
                  -{formatCurrency(operatingExpensesOut)}
                </span>
                <ChevronRight className="h-4 w-4 text-secondary-400 group-hover:translate-x-0.5 transition-transform" />
              </div>
            </div>

            {/* 6. - Lender Repayments (Cash Withdrawals, Clickable) */}
            <div
              onClick={() => {
                if (onOpenExpenses) onOpenExpenses();
              }}
              className="bg-surface border border-border rounded-xl p-3.5 flex items-center justify-between shadow-2xs cursor-pointer hover:border-amber-300 hover:bg-amber-50/30 transition-all group"
            >
              <div className="flex items-center gap-2.5 min-w-0 pr-2">
                <div className="h-8 w-8 rounded-lg bg-amber-50 border border-amber-200 flex items-center justify-center flex-shrink-0 text-amber-700">
                  <ArrowUpRight className="h-4 w-4" />
                </div>
                <div className="min-w-0">
                  <p className="font-semibold text-secondary-900 truncate">
                    - {language === 'ta' ? 'கடன் வழங்குநர் மீள்செலுத்தல்' : 'Lender Repayments'} ({lenderRepaymentsCount})
                  </p>
                  <p className="text-[11px] text-secondary-500">
                    {isCheckpointActive
                      ? `Cash withdrawals since ${openingDateLabel}`
                      : 'Cash withdrawals separate from expenses'}
                  </p>
                </div>
              </div>
              <div className="flex items-center gap-1.5 flex-shrink-0">
                <span className="font-bold font-mono text-amber-800 text-sm">
                  -{formatCurrency(lenderRepaymentsOut)}
                </span>
                <ChevronRight className="h-4 w-4 text-secondary-400 group-hover:translate-x-0.5 transition-transform" />
              </div>
            </div>

            {/* Legacy migration offset row (only shown when checkpoint is NOT active and offset != 0) */}
            {!isCheckpointActive && legacyMigrationOffset !== 0 && (
              <div className="bg-secondary-50 border border-border rounded-xl p-3 flex items-center justify-between">
                <span className="text-secondary-600 font-medium">
                  Legacy Migration Offset
                </span>
                <span className="font-bold font-mono text-secondary-800">
                  {legacyMigrationOffset >= 0 ? '+' : ''}
                  {formatCurrency(legacyMigrationOffset)}
                </span>
              </div>
            )}

            <div className="border-t border-dashed border-border my-2" />

            {/* 7. Net Closing Available Cash */}
            <div className="bg-primary-50 border border-primary-200 rounded-xl p-4 flex items-center justify-between">
              <div className="flex items-center gap-2.5">
                <div className="h-8 w-8 rounded-lg bg-primary-100 flex items-center justify-center text-primary-700">
                  <CheckCircle2 className="h-5 w-5" />
                </div>
                <div>
                  <span className="text-xs font-bold text-secondary-900 uppercase tracking-wide">
                    {t('dashboard.closingAvailableCash') || 'Closing Available Cash'}
                  </span>
                  <p className="text-[10px] text-primary-700 mt-0.5">
                    {t('dashboard.liveOperationalBalance') || 'Live operational balance in hand'}
                  </p>
                </div>
              </div>
              <span className="text-xl sm:text-2xl font-bold font-mono text-primary-800">
                {formatCurrency(availableCash)}
              </span>
            </div>
          </div>
        </div>

        {/* Footer */}
        <div className="p-4 border-t border-border bg-surface flex items-center justify-between flex-shrink-0">
          <span className="text-xs text-secondary-500">
            {summary.active_groups} Active Groups • {summary.active_members} Active Members
          </span>
          <Button size="sm" variant="outline" onClick={onClose}>
            {t('common.close') || 'Close'}
          </Button>
        </div>
      </div>
    </div>,
    document.body
  );
}
