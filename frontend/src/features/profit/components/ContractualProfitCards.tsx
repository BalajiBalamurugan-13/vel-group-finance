import { Card } from '@/components/ui/Card';
import {
  TrendingUp,
  ArrowRight,
  AlertTriangle,
  ChevronRight,
  Receipt,
  ShieldCheck,
} from 'lucide-react';
import { useLanguage } from '@/i18n';
import type { ProfitAuditStatusFilter, ProfitSummary } from '../types';

interface ContractualProfitCardsProps {
  summary?: ProfitSummary;
  onOpenAudit?: (initialStatus: ProfitAuditStatusFilter, title?: string) => void;
}

function formatINR(val?: number | string): string {
  if (val === undefined || val === null) return '₹0';
  const num = typeof val === 'string' ? parseFloat(val) : val;
  if (Number.isNaN(num)) return '₹0';
  return new Intl.NumberFormat('en-IN', {
    style: 'currency',
    currency: 'INR',
    maximumFractionDigits: 0,
  }).format(num);
}

export function ContractualProfitCards({ summary, onOpenAudit }: ContractualProfitCardsProps) {
  const { t, language } = useLanguage();
  const isTa = language === 'ta';

  const capitalDeployed = Number(summary?.total_loan_capital_deployed ?? 0);
  const contractualRepayment = Number(summary?.total_contractual_repayment ?? 0);
  const contractualProfit = Number(summary?.total_contractual_profit ?? 0);
  const actualCollections = Number(summary?.total_actual_collections ?? 0);
  const outstanding = Number(summary?.total_outstanding ?? 0);
  const principalRecovered = Number(summary?.principal_recovered ?? 0);
  const principalRemaining = Number(summary?.principal_remaining ?? 0);

  // R10 Principal-First Recovered Profit Breakdown
  const recoveredProfit = Number(summary?.total_recovered_profit ?? 0);
  const remainingProfit = Number(summary?.remaining_potential_profit ?? 0);
  const settledProfit = Number(summary?.settled_loans_profit ?? 0);
  const settledCount = summary?.settled_loans_count ?? 0;
  const settledCompCount = summary?.settled_completed_groups_count ?? 0;
  const settledCompProfit = Number(summary?.settled_completed_groups_profit ?? 0);
  const settledActCount = summary?.settled_active_groups_count ?? 0;
  const settledActProfit = Number(summary?.settled_active_groups_profit ?? 0);
  const activePartialCount = summary?.active_partial_profit_count ?? 0;
  const activePartialProfit = Number(summary?.active_partial_profit ?? 0);
  const operatingExpenses = Number(summary?.operating_expenses_total ?? 0);
  const lenderRepayments = Number(summary?.lender_repayments_total ?? 0);
  const recoveredAfterOpExp = Number(
    summary?.recovered_profit_after_operating_expenses ?? (recoveredProfit - operatingExpenses),
  );
  const noteCosts = Number(summary?.total_note_cost ?? 0);
  const anomalyCount = summary?.overpayment_anomaly_count ?? 0;
  const anomalyAmt = Number(summary?.total_overpayment_anomaly ?? 0);

  const recoveryPercent =
    capitalDeployed > 0
      ? Math.min(100, Math.round((principalRecovered / capitalDeployed) * 100))
      : 0;

  return (
    <div className="space-y-4">
      {/* Main Cobalt Hero + Stacked Profit Ledger (clear visual hierarchy) */}
      <div className="grid grid-cols-1 lg:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)] gap-4 items-stretch">
        {/* Left: Primary Focal Hero — Total Recovered Profit */}
        <section className="cobalt-hero rounded-[18px] p-5 sm:p-6 flex flex-col justify-between min-h-[188px]">
          <div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-[11px] font-semibold uppercase tracking-[0.12em] text-[#DCE7FF]">
                {isTa ? 'மொத்த மீட்கப்பட்ட லாபம்' : 'Total recovered profit'}
              </span>
              <span className="h-9 w-9 rounded-[10px] bg-white/10 border border-white/25 flex items-center justify-center text-[#ECF3FF]">
                <TrendingUp className="h-[18px] w-[18px]" aria-hidden="true" />
              </span>
            </div>

            <div className="mt-2.5 text-[34px] sm:text-[42px] font-semibold font-mono leading-tight tracking-[-0.03em] text-white">
              {formatINR(recoveredProfit)}
            </div>

            <p className="mt-1.5 text-[12px] text-[#DCE7FF]">
              {isTa
                ? `முடிந்தவை ${settledCount} (${formatINR(settledProfit)}) + பகுதி ${activePartialCount} (${formatINR(activePartialProfit)})`
                : `${settledCount} settled (${formatINR(settledProfit)}) + ${activePartialCount} active partial (${formatINR(activePartialProfit)})`}
            </p>
          </div>

          {onOpenAudit && (
            <button
              type="button"
              onClick={() =>
                onOpenAudit('recovered', isTa ? 'மொத்த மீட்கப்பட்ட லாபம்' : 'Total Recovered Profit')
              }
              className="mt-4 pt-3 border-t border-white/25 w-full flex items-center justify-between text-[13px] font-semibold text-[#ECF3FF] hover:text-white transition-colors min-h-[38px]"
            >
              <span>{isTa ? 'உறுப்பினர் வாரி தணிக்கை' : 'Member-wise audit'}</span>
              <ArrowRight className="h-4 w-4" aria-hidden="true" />
            </button>
          )}
        </section>

        {/* Right: Structured Profit Breakdown List (no wall of cards) */}
        <Card className="overflow-hidden divide-y divide-border flex flex-col">
          {/* 1. Subset: Fully Settled Loans */}
          <button
            type="button"
            disabled={!onOpenAudit}
            onClick={() =>
              onOpenAudit?.(
                'settled',
                isTa ? 'முழுவதும் முடிந்த கடன்களின் லாபம்' : 'Fully Settled Loans Profit',
              )
            }
            className="w-full px-4 py-3.5 bg-primary-50/70 hover:bg-primary-50 transition-colors flex items-center justify-between gap-3 text-left flex-1"
          >
            <div className="min-w-0">
              <div className="flex items-center gap-1.5 flex-wrap">
                <span className="text-[13px] font-semibold text-secondary-900">
                  {isTa ? 'முடிந்த கடன்களின் லாபம்' : 'Fully settled loans'}
                </span>
                <span className="text-[9.5px] font-semibold px-1.5 py-0.5 rounded bg-primary-100 text-primary-800 whitespace-nowrap">
                  {isTa ? 'உட்பிரிவு' : 'Subset'}
                </span>
              </div>
              <p className="text-[11px] text-secondary-500 mt-0.5 leading-snug">
                {isTa
                  ? `${settledCompCount} (${formatINR(settledCompProfit)}) முடிந்த குழு + ${settledActCount} (${formatINR(settledActProfit)}) செயல் குழு • மேலே சேர்க்கப்பட்டுள்ளது`
                  : `${settledCompCount} (${formatINR(settledCompProfit)}) completed + ${settledActCount} (${formatINR(settledActProfit)}) active • Included above`}
              </p>
            </div>
            <div className="flex items-center gap-1.5 flex-shrink-0">
              <span className="text-[18px] sm:text-[20px] font-semibold font-mono text-secondary-900">
                {formatINR(settledProfit)}
              </span>
              {onOpenAudit && <ChevronRight className="h-4 w-4 text-primary-700" />}
            </div>
          </button>

          {/* 2. Remaining Potential Profit */}
          <button
            type="button"
            disabled={!onOpenAudit}
            onClick={() =>
              onOpenAudit?.(
                'active',
                isTa ? 'மீதமுள்ள எதிர்பார்க்கப்படும் லாபம்' : 'Remaining Potential Profit',
              )
            }
            className="w-full px-4 py-3.5 hover:bg-secondary-50/60 transition-colors flex items-center justify-between gap-3 text-left"
          >
            <div className="min-w-0">
              <span className="text-[13px] font-semibold text-secondary-900 block">
                {isTa ? 'மீதமுள்ள எதிர்பார்ப்பு லாபம்' : 'Remaining potential'}
              </span>
              <span className="text-[11px] text-secondary-500 block mt-0.5">
                {isTa ? 'ஒப்பந்த லாபம் − மீட்ட லாபம்' : 'Contractual − recovered'}
              </span>
            </div>
            <div className="flex items-center gap-1.5 flex-shrink-0">
              <span className="text-[18px] sm:text-[20px] font-semibold font-mono text-warning-700">
                {formatINR(remainingProfit)}
              </span>
              {onOpenAudit && <ChevronRight className="h-4 w-4 text-primary-700" />}
            </div>
          </button>

          {/* 3. Agreed Contractual Profit */}
          <button
            type="button"
            disabled={!onOpenAudit}
            onClick={() =>
              onOpenAudit?.(
                'all',
                isTa ? 'அனைத்து கடன் சுழற்சிகள் — லாப தணிக்கை' : 'All Loan Cycles — Profit Audit',
              )
            }
            className="w-full px-4 py-3.5 hover:bg-secondary-50/60 transition-colors flex items-center justify-between gap-3 text-left"
          >
            <div className="min-w-0">
              <span className="text-[13px] font-semibold text-secondary-900 block">
                {t('profit.contractualProfit')}
              </span>
              <span className="text-[11px] text-secondary-500 block mt-0.5">
                {formatINR(contractualRepayment)} − {formatINR(capitalDeployed)}
              </span>
            </div>
            <div className="flex items-center gap-1.5 flex-shrink-0">
              <span className="text-[18px] sm:text-[20px] font-semibold font-mono text-secondary-900">
                {formatINR(contractualProfit)}
              </span>
              {onOpenAudit && <ChevronRight className="h-4 w-4 text-primary-700" />}
            </div>
          </button>

          {/* 4. Recovered minus Recorded Operating Expenses */}
          <button
            type="button"
            disabled={!onOpenAudit}
            onClick={() =>
              onOpenAudit?.(
                'recovered',
                isTa ? 'செலவுக்குப் பிந்தைய மீட்ட லாபம்' : 'Recovered Profit After Operating Expenses',
              )
            }
            className="w-full px-4 py-3.5 hover:bg-secondary-50/60 transition-colors flex items-center justify-between gap-3 text-left"
          >
            <div className="min-w-0">
              <span className="text-[13px] font-semibold text-secondary-900 inline-flex items-center gap-1.5">
                <Receipt className="h-3.5 w-3.5 text-secondary-500" />
                {isTa ? 'செலவுக்குப் பிறகு' : 'Recovered − op. expenses'}
              </span>
              <span className="text-[11px] text-secondary-500 block mt-0.5 leading-snug">
                {isTa
                  ? `இயக்க செலவு ${formatINR(operatingExpenses)} கழிக்கப்பட்டது`
                  : `After ${formatINR(operatingExpenses)} op. expenses`}
              </span>
            </div>
            <div className="flex items-center gap-1.5 flex-shrink-0">
              <span className="text-[18px] sm:text-[20px] font-semibold font-mono text-secondary-900">
                {formatINR(recoveredAfterOpExp)}
              </span>
              {onOpenAudit && <ChevronRight className="h-4 w-4 text-primary-700" />}
            </div>
          </button>
        </Card>
      </div>

      {/* Overpayment Anomaly Alert (if any) */}
      {anomalyCount > 0 && (
        <button
          type="button"
          onClick={() =>
            onOpenAudit?.('anomaly', isTa ? 'அதிக வசூல் முரண்பாடுகள்' : 'Overpayment Anomalies')
          }
          className="w-full text-left flex items-center justify-between gap-2 px-3.5 py-2.5 rounded-[12px] bg-warning-50 border border-warning-100 text-warning-700 text-xs"
        >
          <span className="flex items-center gap-2 font-medium">
            <AlertTriangle className="h-4 w-4 flex-shrink-0" />
            {isTa
              ? `${anomalyCount} கடன் சுழற்சிகளில் ${formatINR(anomalyAmt)} அதிக வசூல் முரண்பாடு உள்ளது (லாபத்தில் சேர்க்கப்படவில்லை).`
              : `${anomalyCount} loan cycle(s) have ${formatINR(anomalyAmt)} in overpayment anomalies (excluded from recovered profit).`}
          </span>
          {onOpenAudit && <ChevronRight className="h-4 w-4 flex-shrink-0" />}
        </button>
      )}

      {/* Capital & Repayment Ledger + Principal Recovery Bar */}
      <Card className="p-4 sm:p-5 space-y-3">
        <div className="flex items-center justify-between gap-2">
          <h3 className="text-[14px] font-semibold text-secondary-900 flex items-center gap-2">
            <ShieldCheck className="h-4 w-4 text-primary-600" />
            {isTa ? 'முதலீடு மற்றும் வசூல்' : 'Capital & repayment'}
          </h3>
          <span className="text-xs font-semibold text-primary-700 font-mono">
            {recoveryPercent}% {isTa ? 'அசல் மீட்பு' : 'principal recovered'}
          </span>
        </div>

        <div className="divide-y divide-border text-[13px]">
          <div className="flex items-center justify-between py-2.5">
            <span className="text-secondary-600">{t('profit.loanCapitalDeployed')}</span>
            <strong className="font-semibold font-mono text-secondary-900">
              {formatINR(capitalDeployed)}
            </strong>
          </div>
          <div className="flex items-center justify-between py-2.5">
            <span className="text-secondary-600">{t('profit.contractualRepayment')}</span>
            <strong className="font-semibold font-mono text-secondary-900">
              {formatINR(contractualRepayment)}
            </strong>
          </div>
          <div className="flex items-center justify-between py-2.5">
            <span className="text-secondary-600">{t('profit.actualCollections')}</span>
            <strong className="font-semibold font-mono text-success-700">
              {formatINR(actualCollections)}
            </strong>
          </div>
          <div className="flex items-center justify-between py-2.5">
            <span className="text-secondary-600">{t('profit.principalRecovered')}</span>
            <strong className="font-semibold font-mono text-secondary-900">
              {formatINR(principalRecovered)}
            </strong>
          </div>
          <div className="flex items-center justify-between py-2.5">
            <span className="text-secondary-600">{t('profit.principalRemaining')}</span>
            <strong className="font-semibold font-mono text-secondary-900">
              {formatINR(principalRemaining)}
            </strong>
          </div>
          <div className="flex items-center justify-between py-2.5">
            <span className="text-secondary-600">{t('profit.totalOutstanding')}</span>
            <strong className="font-semibold font-mono text-warning-700">
              {formatINR(outstanding)}
            </strong>
          </div>
        </div>

        <div className="w-full bg-primary-50 rounded-full h-2 overflow-hidden">
          <div
            className="bg-primary-600 h-2 rounded-full transition-all duration-300"
            style={{ width: `${recoveryPercent}%` }}
          />
        </div>

        {/* Essential Accounting Distinctions */}
        <div className="rounded-[10px] bg-primary-50/70 border border-border px-3 py-2.5 text-[11.5px] text-secondary-700 leading-relaxed">
          {isTa
            ? `குறிப்பு கட்டணம் ${formatINR(noteCosts)} தனி; கடன் வழங்குநர் மீள்செலுத்தல் ${formatINR(lenderRepayments)} பணம் மட்டுமே (கடன் லாபக் கழித்தல் அல்ல). இது நிகர கணக்கு லாபமோ கையிருப்பு ரொக்கமோ அல்ல.`
            : `Settled profit is included in total recovered profit. Note costs ${formatINR(noteCosts)} are separate; lender repayments ${formatINR(lenderRepayments)} reduce cash only, not loan profit. Distinct from Available Cash and not net accounting profit.`}
        </div>
      </Card>
    </div>
  );
}
