import { useEffect } from 'react';
import { createPortal } from 'react-dom';
import { Calendar, History, Users, Wallet, X } from 'lucide-react';
import { Button } from '@/components/ui/Button';
import { Badge } from '@/components/ui/Badge';
import { useLanguage } from '@/i18n';
import { formatCurrency, formatDate } from '@/utils/format';
import { useGroupRounds } from '../hooks/useGroups';
import type { Group } from '../types';

interface GroupRoundHistoryModalProps {
  group: Group | null;
  isOpen: boolean;
  onClose: () => void;
}

export function GroupRoundHistoryModal({
  group,
  isOpen,
  onClose,
}: GroupRoundHistoryModalProps) {
  const { language } = useLanguage();
  const ta = language === 'ta';
  const { data: rounds = [], isLoading, error } = useGroupRounds(
    group?.id || '',
    isOpen && Boolean(group?.id),
  );

  useEffect(() => {
    if (!isOpen) return;
    const orig = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => {
      document.body.style.overflow = orig;
      window.removeEventListener('keydown', onKey);
    };
  }, [isOpen, onClose]);

  if (!isOpen || !group) return null;

  return createPortal(
    <div
      className="fixed inset-0 z-modal flex items-end sm:items-center justify-center p-0 sm:p-4 bg-secondary-900/60 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="flex flex-col w-full sm:max-w-3xl max-h-[92dvh] sm:max-h-[88dvh] rounded-t-2xl sm:rounded-2xl bg-surface shadow-2xl border border-border overflow-hidden">
        <div className="flex items-center justify-between px-5 py-3.5 border-b border-border bg-surface shrink-0">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <History className="h-4 w-4 text-primary-600" />
              <h2 className="text-base font-bold text-secondary-900 truncate">
                {ta ? 'சுற்று வரலாறு' : 'Round History'} — {group.group_name}
              </h2>
            </div>
            <p className="text-xs text-secondary-500 mt-0.5">
              {group.group_code} • {rounds.length} {ta ? 'சுற்றுகள்' : rounds.length === 1 ? 'round' : 'rounds'}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg p-1.5 text-secondary-400 hover:bg-secondary-100 hover:text-secondary-600"
            aria-label="Close"
          >
            <X className="w-5 h-5" />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto px-5 py-4 space-y-4">
          {isLoading ? (
            <div className="py-10 text-center text-sm text-secondary-500">
              {ta ? 'ஏற்றப்படுகிறது...' : 'Loading round history...'}
            </div>
          ) : error ? (
            <div className="rounded-xl border border-error-200 bg-error-50 p-3 text-sm text-error-700">
              {ta ? 'சுற்று வரலாற்றை ஏற்ற முடியவில்லை.' : 'Failed to load round history.'}
            </div>
          ) : (
            [...rounds]
              .sort((a, b) => b.round_number - a.round_number)
              .map((rnd) => (
                <div
                  key={rnd.round_id}
                  className="rounded-xl border border-border bg-surface overflow-hidden shadow-xs"
                >
                  <div className="px-4 py-3 bg-secondary-50/80 border-b border-border flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="inline-flex items-center px-2 py-0.5 rounded-md text-xs font-bold bg-primary-600 text-white">
                        {ta ? `சுற்று ${rnd.round_number}` : `Round ${rnd.round_number}`}
                      </span>
                      <span className="font-semibold text-sm text-secondary-900">
                        {rnd.scheme_name}
                      </span>
                      {rnd.round_code && (
                        <span className="text-[10px] font-mono text-secondary-500">
                          {rnd.round_code}
                        </span>
                      )}
                    </div>
                    <Badge
                      variant={
                        rnd.status === 'Active'
                          ? 'success'
                          : rnd.status === 'Completed'
                            ? 'info'
                            : 'neutral'
                      }
                    >
                      {rnd.status}
                    </Badge>
                  </div>

                  <div className="p-4 space-y-3 text-xs">
                    <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
                      <div className="rounded-lg bg-secondary-50 p-2">
                        <div className="text-[10px] uppercase text-secondary-500">
                          {ta ? 'தொடக்கம்' : 'Dates'}
                        </div>
                        <div className="font-semibold text-secondary-900 mt-0.5 flex items-center gap-1">
                          <Calendar className="h-3 w-3 text-secondary-400" />
                          {rnd.start_date ? formatDate(rnd.start_date) : '—'}
                        </div>
                      </div>
                      <div className="rounded-lg bg-secondary-50 p-2">
                        <div className="text-[10px] uppercase text-secondary-500">
                          {ta ? 'வழங்கல்' : 'Disbursed'}
                        </div>
                        <div className="font-bold text-secondary-900 mt-0.5">
                          {formatCurrency(Number(rnd.total_net_cash_disbursed))}
                        </div>
                      </div>
                      <div className="rounded-lg bg-emerald-50/70 p-2">
                        <div className="text-[10px] uppercase text-emerald-700">
                          {ta ? 'வசூல்' : 'Collected'}
                        </div>
                        <div className="font-bold text-emerald-800 mt-0.5">
                          {formatCurrency(Number(rnd.total_collected))}
                        </div>
                      </div>
                      <div className="rounded-lg bg-secondary-50 p-2">
                        <div className="text-[10px] uppercase text-secondary-500">
                          {ta ? 'வார தவணை' : 'Installment'}
                        </div>
                        <div className="font-semibold text-secondary-900 mt-0.5">
                          {formatCurrency(Number(rnd.weekly_installment))} × {rnd.total_weeks}w
                        </div>
                      </div>
                    </div>

                    {/* Funding & Linked Investments */}
                    <div className="flex flex-wrap items-center gap-2 text-[11px] text-secondary-600">
                      <Wallet className="h-3.5 w-3.5 text-primary-600" />
                      <span className="font-medium">{rnd.funding_source}</span>
                      {rnd.recycled_sub_type === 'Recycled + Owner Investment' && (
                        <span className="text-cyan-800 font-semibold">
                          ({ta ? 'சொந்த பணம்' : 'Owner Cash'}: {formatCurrency(Number(rnd.owner_investment_amount))})
                        </span>
                      )}
                      {rnd.investments.map((inv) => (
                        <span
                          key={inv.id}
                          className="inline-flex items-center px-1.5 py-0.5 rounded bg-amber-50 border border-amber-200 text-amber-800 font-mono text-[10px]"
                        >
                          {inv.investment_code}: {formatCurrency(Number(inv.amount))}
                        </span>
                      ))}
                    </div>

                    {/* Participants */}
                    <div>
                      <div className="text-[11px] font-semibold text-secondary-600 mb-1.5 flex items-center gap-1">
                        <Users className="h-3.5 w-3.5" />
                        <span>
                          {rnd.member_count} {ta ? 'உறுப்பினர்கள்' : 'members'}
                        </span>
                      </div>
                      <div className="divide-y divide-border rounded-lg border border-border overflow-hidden">
                        {rnd.members.map((m) => (
                          <div
                            key={`${rnd.round_id}-${m.member_id}`}
                            className="flex flex-wrap items-center justify-between gap-2 px-3 py-1.5 bg-surface"
                          >
                            <div className="flex items-center gap-2 min-w-0">
                              <span className="font-medium text-secondary-900">{m.member_name}</span>
                              <span className="text-[10px] font-mono text-secondary-400 whitespace-nowrap shrink-0">
                                {m.member_code}
                              </span>
                              <span className="text-[10px] px-1.5 py-0.2 rounded bg-secondary-100 text-secondary-600">
                                {m.membership_role}
                              </span>
                              <span className="text-[10px] px-1.5 py-0.2 rounded bg-primary-50 text-primary-700">
                                {m.member_status_in_round}
                              </span>
                            </div>
                            <div className="font-mono text-[11px] text-secondary-700">
                              {formatCurrency(Number(m.total_paid))} / {formatCurrency(Number(rnd.scheme_weekly_installment) * rnd.total_weeks)}
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  </div>
                </div>
              ))
          )}
        </div>

        <div className="shrink-0 border-t border-border bg-surface px-5 py-3 pb-[max(0.75rem,env(safe-area-inset-bottom,0px))] flex justify-end">
          <Button variant="outline" size="sm" onClick={onClose}>
            {ta ? 'மூடு' : 'Close'}
          </Button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
