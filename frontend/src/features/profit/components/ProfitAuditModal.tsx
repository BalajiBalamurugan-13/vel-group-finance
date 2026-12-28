/**
 * VEL Finance — Member-Wise Recovered Profit Audit Modal
 * =======================================================
 * Lazy-loaded slide-over/modal showing principal-first profit tracking
 * per individual loan cycle (never edited installment amounts, never
 * hardcoded profit values, renewal-safe via loan_cycle_id).
 *
 * When a date range is selected, the backend allocates profit
 * chronologically AFTER principal is recovered (never resets principal
 * at the selected start date).
 */
import { useEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  X,
  Search,
  AlertTriangle,
  RefreshCw,
  Calendar,
  TrendingUp,
} from 'lucide-react';
import { Button } from '@/components/ui/Button';
import { useLanguage } from '@/i18n';
import { useProfitAudit } from '../hooks/useProfit';
import type { ProfitAuditMemberItem, ProfitAuditStatusFilter } from '../types';

interface ProfitAuditModalProps {
  isOpen: boolean;
  onClose: () => void;
  initialStatus?: ProfitAuditStatusFilter;
  titleOverride?: string;
}

/** Exact integer-paise parser for safe client-side filtered totals (zero float drift). */
function toPaise(val?: string | number | null): bigint {
  if (val === undefined || val === null) return 0n;
  const s = String(val).trim();
  if (!s) return 0n;
  const neg = s.startsWith('-');
  const clean = neg ? s.slice(1) : s;
  const [intPart = '0', fracPart = ''] = clean.split('.');
  const frac = (fracPart + '00').slice(0, 2);
  const abs = BigInt(intPart.replace(/[^0-9]/g, '') || '0') * 100n + BigInt(frac.replace(/[^0-9]/g, '') || '0');
  return neg ? -abs : abs;
}

function formatPaiseINR(paise: bigint): string {
  const neg = paise < 0n;
  const abs = neg ? -paise : paise;
  const rupees = Number(abs / 100n);
  const frac = abs % 100n;
  const formatted = new Intl.NumberFormat('en-IN', {
    style: 'currency',
    currency: 'INR',
    minimumFractionDigits: frac === 0n ? 0 : 2,
    maximumFractionDigits: 2,
  }).format(rupees + Number(frac) / 100);
  return neg ? `-${formatted}` : formatted;
}

function formatINR(val?: string | number | null): string {
  return formatPaiseINR(toPaise(val));
}

export function ProfitAuditModal({
  isOpen,
  onClose,
  initialStatus = 'all',
  titleOverride,
}: ProfitAuditModalProps) {
  const { language } = useLanguage();
  const isTa = language === 'ta';

  const [statusFilter, setStatusFilter] = useState<ProfitAuditStatusFilter>(initialStatus);
  const [groupFilter, setGroupFilter] = useState<string>('all');
  const [search, setSearch] = useState<string>('');
  const [fromDate, setFromDate] = useState<string>('');
  const [toDate, setToDate] = useState<string>('');

  useEffect(() => {
    if (isOpen) {
      setStatusFilter(initialStatus);
      setGroupFilter('all');
      setSearch('');
      setFromDate('');
      setToDate('');
    }
  }, [isOpen, initialStatus]);

  useEffect(() => {
    if (!isOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => {
      window.removeEventListener('keydown', onKey);
      document.body.style.overflow = prevOverflow;
    };
  }, [isOpen, onClose]);

  const dateFilterActive = Boolean(fromDate || toDate);

  // Lazy-loaded ONLY when modal is open; only re-fetches when date range changes
  const {
    data: audit,
    isLoading,
    isError,
    isFetching,
    refetch,
  } = useProfitAudit(
    dateFilterActive
      ? { from_date: fromDate || undefined, to_date: toDate || undefined }
      : undefined,
    { enabled: isOpen },
  );

  const filteredItems = useMemo<ProfitAuditMemberItem[]>(() => {
    const all = audit?.items ?? [];
    const q = search.trim().toLowerCase();

    return all.filter((it) => {
      if (groupFilter !== 'all' && it.group_id !== groupFilter) return false;

      if (statusFilter !== 'all') {
        if (statusFilter === 'settled' && !it.is_fully_settled) return false;
        if (statusFilter === 'settled_completed_group' && !(it.is_fully_settled && it.group_status === 'Completed')) return false;
        if (statusFilter === 'settled_active_group' && !(it.is_fully_settled && it.group_status !== 'Completed')) return false;
        if (statusFilter === 'active' && it.cycle_status !== 'Active') return false;
        if (statusFilter === 'active_partial' && !(it.cycle_status === 'Active' && toPaise(it.recovered_profit) > 0n)) return false;
        if (statusFilter === 'recovered' && toPaise(it.recovered_profit) <= 0n) return false;
        if (statusFilter === 'completed' && it.cycle_status !== 'Completed') return false;
        if (statusFilter === 'closed' && it.member_status !== 'Closed') return false;
        if (statusFilter === 'anomaly' && !it.has_overpayment_anomaly) return false;
      }

      if (q) {
        const hay = `${it.member_name} ${it.member_code ?? ''} ${it.group_name} ${it.group_code ?? ''} ${it.cycle_code ?? ''} ${it.location} ${it.scheme_name}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [audit?.items, groupFilter, statusFilter, search]);

  const totals = useMemo(() => {
    let p = 0n;
    let paid = 0n;
    let prinRec = 0n;
    let agreed = 0n;
    let rec = 0n;
    let rem = 0n;
    let overpay = 0n;
    let pPaid = 0n;
    let pPrin = 0n;
    let pRec = 0n;

    for (const it of filteredItems) {
      p += toPaise(it.scheme_principal);
      paid += toPaise(it.actual_paid);
      prinRec += toPaise(it.principal_recovered);
      agreed += toPaise(it.agreed_profit);
      rec += toPaise(it.recovered_profit);
      rem += toPaise(it.remaining_profit);
      overpay += toPaise(it.overpayment_amount);
      pPaid += toPaise(it.period_paid);
      pPrin += toPaise(it.period_principal_recovered);
      pRec += toPaise(it.period_recovered_profit);
    }

    return { p, paid, prinRec, agreed, rec, rem, overpay, pPaid, pPrin, pRec };
  }, [filteredItems]);

  if (!isOpen) return null;

  const modalTitle =
    titleOverride || (isTa ? 'உறுப்பினர் வாரியான லாப தணிக்கை' : 'Member-Wise Profit Audit');

  const statusBadge = (it: ProfitAuditMemberItem) => {
    if (it.has_overpayment_anomaly) {
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold bg-amber-100 text-amber-900 border border-amber-300">
          <AlertTriangle className="h-3 w-3" />
          {isTa ? 'அதிக வசூல்' : 'Overpaid'}
        </span>
      );
    }
    if (it.is_early_closure) {
      return (
        <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-sky-100 text-sky-900">
          {isTa ? 'முன்கூட்டிய முடிவு' : 'Early Closed'}
        </span>
      );
    }
    if (it.is_fully_settled) {
      return (
        <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-emerald-100 text-emerald-900">
          {isTa ? 'முழுவதும் முடிந்தது' : 'Settled'}
        </span>
      );
    }
    if (toPaise(it.recovered_profit) > 0n) {
      return (
        <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-blue-100 text-blue-900">
          {isTa ? 'செயலில் (லாபம்)' : 'Active • Profit'}
        </span>
      );
    }
    return (
      <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-secondary-100 text-secondary-700">
        {isTa ? 'அசல் மீட்பு' : 'Principal Stage'}
      </span>
    );
  };

  return createPortal(
    <div
      className="fixed inset-0 z-modal flex items-end sm:items-center justify-center p-0 sm:p-4 bg-secondary-900/60 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      aria-labelledby="profit-audit-title"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="w-full max-w-6xl h-[92dvh] sm:h-[88vh] bg-surface rounded-t-2xl sm:rounded-2xl border border-border shadow-2xl flex flex-col overflow-hidden">
        {/* Header */}
        <div className="flex items-center justify-between px-4 sm:px-6 py-3.5 border-b border-border bg-surface flex-shrink-0">
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="h-9 w-9 rounded-xl bg-primary-50 border border-border flex items-center justify-center text-primary-700 flex-shrink-0">
              <TrendingUp className="h-5 w-5" />
            </div>
            <div className="min-w-0">
              <h2 id="profit-audit-title" className="text-base font-bold text-secondary-900 truncate">
                {modalTitle}
              </h2>
              <p className="text-[11px] text-secondary-500 truncate">
                {isTa
                  ? 'அசல் முதல் மீட்பு முறை • தனிப்பட்ட கடன் சுழற்சி வாரியாக'
                  : 'Principal-first tracking per individual loan cycle • Capped at agreed profit'}
              </p>
            </div>
          </div>
          <button
            onClick={onClose}
            className="rounded-lg p-2 text-secondary-400 hover:bg-secondary-100 hover:text-secondary-700"
            aria-label="Close profit audit"
          >
            <X className="w-5 h-5" />
          </button>
        </div>

        {/* Filters */}
        <div className="p-3 sm:p-4 bg-secondary-50/70 border-b border-border space-y-2.5 flex-shrink-0">
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-2">
            {/* Search */}
            <div className="relative lg:col-span-2">
              <Search className="absolute left-3 top-2.5 h-4 w-4 text-secondary-400" />
              <input
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder={isTa ? 'பெயர், குறியீடு, குழு, சுழற்சி...' : 'Search member, code, group, cycle...'}
                className="w-full h-9 pl-9 pr-3 bg-surface border border-border rounded-lg text-xs text-secondary-900 placeholder:text-secondary-400 focus:outline-none focus:ring-1 focus:ring-primary-500"
              />
            </div>

            {/* Status */}
            <select
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value as ProfitAuditStatusFilter)}
              aria-label="Filter by loan status"
              className="h-9 px-2.5 bg-surface border border-border rounded-lg text-xs text-secondary-900 focus:outline-none focus:ring-1 focus:ring-primary-500"
            >
              <option value="all">{isTa ? 'அனைத்து கடன்கள்' : 'All Loan Cycles'}</option>
              <option value="recovered">{isTa ? 'லாபம் மீட்டவை மட்டும்' : 'With Recovered Profit'}</option>
              <option value="settled">{isTa ? 'முழுவதும் முடிந்தவை (அனைத்தும்)' : 'Fully Settled (All)'}</option>
              <option value="settled_completed_group">{isTa ? 'முடிந்த குழுக்களில்' : 'Settled (Completed Groups)'}</option>
              <option value="settled_active_group">{isTa ? 'செயலில் உள்ள குழுக்களில் முடிந்தவை' : 'Settled (Active Groups)'}</option>
              <option value="active_partial">{isTa ? 'செயலில் • பகுதி லாபம்' : 'Active (Partial Profit)'}</option>
              <option value="active">{isTa ? 'செயலில் உள்ளவை (அனைத்தும்)' : 'Active (All)'}</option>
              <option value="completed">{isTa ? 'முடிந்த சுழற்சி' : 'Completed Cycles'}</option>
              <option value="closed">{isTa ? 'முன்கூட்டிய முடிவு (Closed)' : 'Early Closed'}</option>
              {(audit?.overpayment_count ?? 0) > 0 && (
                <option value="anomaly">{isTa ? 'அதிக வசூல் முரண்பாடுகள்' : 'Overpayment Anomalies'}</option>
              )}
            </select>

            {/* Group */}
            <select
              value={groupFilter}
              onChange={(e) => setGroupFilter(e.target.value)}
              aria-label="Filter by group"
              className="h-9 px-2.5 bg-surface border border-border rounded-lg text-xs text-secondary-900 focus:outline-none focus:ring-1 focus:ring-primary-500"
            >
              <option value="all">{isTa ? 'அனைத்து குழுக்கள்' : 'All Groups'}</option>
              {(audit?.groups ?? []).map((g) => (
                <option key={g.id} value={g.id}>
                  {g.group_code ? `${g.group_code} — ` : ''}{g.group_name} ({g.status})
                </option>
              ))}
            </select>

            {/* Clear dates */}
            <div className="flex items-center gap-1.5">
              <div className="relative flex-1 min-w-0">
                <Calendar className="absolute left-2 top-2.5 h-3.5 w-3.5 text-secondary-400 pointer-events-none" />
                <input
                  type="date"
                  value={fromDate}
                  onChange={(e) => setFromDate(e.target.value)}
                  aria-label="From date"
                  className="w-full h-9 pl-7 pr-1.5 bg-surface border border-border rounded-lg text-[11px] text-secondary-900"
                />
              </div>
              <input
                type="date"
                value={toDate}
                onChange={(e) => setToDate(e.target.value)}
                aria-label="To date"
                className="w-full flex-1 min-w-0 h-9 px-2 bg-surface border border-border rounded-lg text-[11px] text-secondary-900"
              />
              {dateFilterActive && (
                <button
                  onClick={() => {
                    setFromDate('');
                    setToDate('');
                  }}
                  className="text-[11px] text-secondary-500 hover:text-error-600 px-1.5 whitespace-nowrap"
                  title="Clear date filter"
                >
                  {isTa ? 'நீக்கு' : 'Clear'}
                </button>
              )}
            </div>
          </div>

          {dateFilterActive && (
            <p className="text-[11px] text-blue-800 bg-blue-50 border border-blue-200 rounded-lg px-2.5 py-1">
              {isTa
                ? 'தேதி வடிகட்டி: அசல் முழுமையாக மீட்கப்பட்ட பிறகே காலவரிசைப்படி வசூல்களிலிருந்து லாபம் ஒதுக்கப்படும்.'
                : 'Date filter uses chronological principal-first allocation — principal recovery is never reset at the start date.'}
            </p>
          )}

          {/* Filtered Summary Strip */}
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2 text-[11px]">
            <div className="bg-surface border border-border rounded-lg px-2.5 py-1.5">
              <span className="text-secondary-400 block">{isTa ? 'சுழற்சிகள்' : 'Cycles'}</span>
              <span className="font-bold text-secondary-900">{filteredItems.length}</span>
            </div>
            <div className="bg-surface border border-border rounded-lg px-2.5 py-1.5">
              <span className="text-secondary-400 block">{isTa ? 'திட்ட அசல்' : 'Principal'}</span>
              <span className="font-bold font-mono text-secondary-900">{formatPaiseINR(totals.p)}</span>
            </div>
            <div className="bg-surface border border-border rounded-lg px-2.5 py-1.5">
              <span className="text-secondary-400 block">{dateFilterActive ? (isTa ? 'கால வசூல்' : 'Period Paid') : (isTa ? 'செலுத்தியது' : 'Actual Paid')}</span>
              <span className="font-bold font-mono text-secondary-900">{formatPaiseINR(dateFilterActive ? totals.pPaid : totals.paid)}</span>
            </div>
            <div className="bg-surface border border-border rounded-lg px-2.5 py-1.5">
              <span className="text-secondary-400 block">{dateFilterActive ? (isTa ? 'கால அசல் மீட்பு' : 'Period Prin. Rec.') : (isTa ? 'அசல் மீட்பு' : 'Prin. Recovered')}</span>
              <span className="font-bold font-mono text-blue-800">{formatPaiseINR(dateFilterActive ? totals.pPrin : totals.prinRec)}</span>
            </div>
            <div className="bg-emerald-50 border border-emerald-200 rounded-lg px-2.5 py-1.5">
              <span className="text-emerald-700 block">{dateFilterActive ? (isTa ? 'கால லாப மீட்பு' : 'Period Profit Rec.') : (isTa ? 'மீட்ட லாபம்' : 'Profit Recovered')}</span>
              <span className="font-bold font-mono text-emerald-900">{formatPaiseINR(dateFilterActive ? totals.pRec : totals.rec)}</span>
            </div>
            <div className="bg-amber-50 border border-amber-200 rounded-lg px-2.5 py-1.5">
              <span className="text-amber-700 block">{isTa ? 'மீத லாபம்' : 'Remaining Profit'}</span>
              <span className="font-bold font-mono text-amber-900">{formatPaiseINR(totals.rem)}</span>
            </div>
          </div>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-3 sm:p-4">
          {isLoading ? (
            <div className="py-16 text-center text-xs text-secondary-500 flex items-center justify-center gap-2">
              <RefreshCw className="h-4 w-4 animate-spin" />
              {isTa ? 'தணிக்கை விவரங்கள் ஏற்றப்படுகின்றன…' : 'Loading member-wise profit audit…'}
            </div>
          ) : isError ? (
            <div className="py-16 text-center space-y-3">
              <AlertTriangle className="h-10 w-10 text-error-500 mx-auto" />
              <p className="text-sm font-semibold text-secondary-900">
                {isTa ? 'தணிக்கை விவரங்களை ஏற்ற முடியவில்லை' : 'Unable to load profit audit'}
              </p>
              <Button variant="outline" size="sm" onClick={() => refetch()}>
                <RefreshCw className="h-3.5 w-3.5 mr-1.5" />
                {isTa ? 'மீண்டும் முயற்சி' : 'Retry'}
              </Button>
            </div>
          ) : filteredItems.length === 0 ? (
            <div className="py-16 text-center text-xs text-secondary-500">
              {isTa ? 'தேர்ந்தெடுத்த வடிகட்டிகளுக்கு பொருத்தமான கடன்கள் இல்லை.' : 'No loan cycles match the selected filters.'}
            </div>
          ) : (
            <>
              {/* Desktop Table */}
              <div className="hidden md:block overflow-x-auto border border-border rounded-xl">
                <table className="w-full text-left text-xs">
                  <thead className="bg-secondary-50 text-secondary-600 uppercase text-[10px] tracking-wider sticky top-0">
                    <tr>
                      <th className="px-3 py-2.5">{isTa ? 'உறுப்பினர்' : 'Member'}</th>
                      <th className="px-3 py-2.5">{isTa ? 'குழு / சுழற்சி' : 'Group / Cycle'}</th>
                      <th className="px-3 py-2.5 text-right">{isTa ? 'அசல்' : 'Principal'}</th>
                      <th className="px-3 py-2.5 text-right">{isTa ? 'செலுத்தியது' : 'Paid'}</th>
                      <th className="px-3 py-2.5 text-right">{isTa ? 'அசல் மீட்பு' : 'Prin. Rec.'}</th>
                      <th className="px-3 py-2.5 text-right">{isTa ? 'ஒப்பந்த லாபம்' : 'Agreed Profit'}</th>
                      <th className="px-3 py-2.5 text-right">{dateFilterActive ? (isTa ? 'கால லாபம்' : 'Period Profit') : (isTa ? 'மீட்ட லாபம்' : 'Recovered')}</th>
                      <th className="px-3 py-2.5 text-right">{isTa ? 'மீத லாபம்' : 'Remaining'}</th>
                      <th className="px-3 py-2.5">{isTa ? 'நிலை' : 'Status'}</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border bg-surface">
                    {filteredItems.map((it) => (
                      <tr key={it.loan_cycle_id} className="hover:bg-secondary-50/70">
                        <td className="px-3 py-2">
                          <div className="font-semibold text-secondary-900">{it.member_name}</div>
                          <div className="text-[10px] text-secondary-400 font-mono">
                            {it.member_code || '—'}
                          </div>
                        </td>
                        <td className="px-3 py-2">
                          <div className="text-secondary-800">{it.group_name}</div>
                          <div className="text-[10px] text-secondary-400 font-mono">
                            {it.group_code} • {it.cycle_code || `Cycle ${it.cycle_number}`}
                          </div>
                        </td>
                        <td className="px-3 py-2 text-right font-mono">{formatINR(it.scheme_principal)}</td>
                        <td className="px-3 py-2 text-right font-mono">
                          {formatINR(it.actual_paid)}
                          {it.has_overpayment_anomaly && (
                            <div className="text-[10px] text-amber-800 font-semibold">
                              +{formatINR(it.overpayment_amount)}
                            </div>
                          )}
                        </td>
                        <td className="px-3 py-2 text-right font-mono text-blue-800">{formatINR(it.principal_recovered)}</td>
                        <td className="px-3 py-2 text-right font-mono text-secondary-700">{formatINR(it.agreed_profit)}</td>
                        <td className="px-3 py-2 text-right font-mono font-bold text-emerald-700">
                          {formatINR(dateFilterActive ? it.period_recovered_profit : it.recovered_profit)}
                          {dateFilterActive && (
                            <div className="text-[10px] font-normal text-secondary-400">
                              All: {formatINR(it.recovered_profit)}
                            </div>
                          )}
                        </td>
                        <td className="px-3 py-2 text-right font-mono text-amber-800">{formatINR(it.remaining_profit)}</td>
                        <td className="px-3 py-2">{statusBadge(it)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              {/* Mobile Cards */}
              <div className="md:hidden space-y-2.5">
                {filteredItems.map((it) => (
                  <div key={it.loan_cycle_id} className="bg-surface border border-border rounded-xl p-3 space-y-2 shadow-2xs">
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <p className="text-xs font-bold text-secondary-900 truncate">{it.member_name}</p>
                        <p className="text-[10px] text-secondary-500 font-mono truncate">
                          {it.member_code} • {it.group_name} ({it.cycle_code || `C${it.cycle_number}`})
                        </p>
                      </div>
                      <div className="flex-shrink-0">{statusBadge(it)}</div>
                    </div>
                    <div className="grid grid-cols-3 gap-2 text-[10px] pt-2 border-t border-border">
                      <div>
                        <span className="text-secondary-400 block">{isTa ? 'அசல்' : 'Principal'}</span>
                        <span className="font-mono font-semibold">{formatINR(it.scheme_principal)}</span>
                      </div>
                      <div>
                        <span className="text-secondary-400 block">{isTa ? 'செலுத்தியது' : 'Paid'}</span>
                        <span className="font-mono font-semibold">{formatINR(it.actual_paid)}</span>
                      </div>
                      <div>
                        <span className="text-secondary-400 block">{isTa ? 'அசல் மீட்பு' : 'Prin. Rec.'}</span>
                        <span className="font-mono font-semibold text-blue-800">{formatINR(it.principal_recovered)}</span>
                      </div>
                      <div>
                        <span className="text-secondary-400 block">{isTa ? 'ஒப்பந்த லாபம்' : 'Agreed'}</span>
                        <span className="font-mono font-semibold">{formatINR(it.agreed_profit)}</span>
                      </div>
                      <div>
                        <span className="text-emerald-700 block">{dateFilterActive ? (isTa ? 'கால லாபம்' : 'Period Prof.') : (isTa ? 'மீட்ட லாபம்' : 'Recovered')}</span>
                        <span className="font-mono font-bold text-emerald-700">
                          {formatINR(dateFilterActive ? it.period_recovered_profit : it.recovered_profit)}
                        </span>
                      </div>
                      <div>
                        <span className="text-amber-700 block">{isTa ? 'மீத லாபம்' : 'Remaining'}</span>
                        <span className="font-mono font-semibold text-amber-800">{formatINR(it.remaining_profit)}</span>
                      </div>
                    </div>
                    {it.has_overpayment_anomaly && (
                      <div className="text-[10px] text-amber-900 bg-amber-50 border border-amber-200 rounded px-2 py-1">
                        {isTa ? 'அதிக வசூல் முரண்பாடு:' : 'Overpayment anomaly:'} {formatINR(it.overpayment_amount)}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </>
          )}
        </div>

        {/* Footer */}
        <div className="px-4 sm:px-6 py-2.5 border-t border-border bg-secondary-50/70 flex items-center justify-between text-[11px] text-secondary-500 flex-shrink-0">
          <span>
            {isFetching && !isLoading
              ? (isTa ? 'புதுப்பிக்கப்படுகிறது…' : 'Refreshing…')
              : `${filteredItems.length} ${isTa ? 'கடன் சுழற்சிகள்' : 'loan cycles'}`}
          </span>
          <Button variant="outline" size="sm" onClick={onClose}>
            {isTa ? 'மூடு' : 'Close'}
          </Button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
