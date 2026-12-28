import { useState, useEffect, useMemo, useCallback } from 'react';
import { createPortal } from 'react-dom';
import {
  Calendar,
  Zap,
  AlertCircle,
  X,
  Layers,
  ChevronDown,
  ChevronUp,
  Clock,
  Sparkles,
  Users,
  Search,
} from 'lucide-react';
import { Button } from '@/components/ui/Button';
import { formatCurrency } from '@/utils/format';
import { useGroups } from '@/features/groups';
import { usePlacesRoute, sortGroupsByRoute } from '@/features/places';
import {
  useRecordWeekPreview,
  useRecordWholeWeek,
} from '../hooks/useCollections';
import type { EligibleMemberPreview, RecordWeekResponse } from '../types';
import { useLanguage } from '@/i18n';
import { cn } from '@/lib/cn';

interface RecordWholeWeekModalProps {
  isOpen: boolean;
  onClose: () => void;
  onSuccess: (result: RecordWeekResponse) => void;
}

// 0=Sunday, 1=Monday, ..., 6=Saturday (matches JS getDay())
export type CollectionDayFilter = 'all' | number;

const DAY_NAMES = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'] as const;
const DAY_NAMES_TA = ['ஞாயிறு', 'திங்கள்', 'செவ்வாய்', 'புதன்', 'வியாழன்', 'வெள்ளி', 'சனி'] as const;

/** Returns the nearest (past or current) occurrence of the given weekday (0=Sun..6=Sat). */
function getNearestWeekday(targetDow: number): string {
  const d = new Date();
  const today = d.getDay();
  const diff = today >= targetDow ? -(today - targetDow) : -(7 - targetDow + today);
  d.setDate(d.getDate() + diff);
  return d.toISOString().split('T')[0];
}

function getToday(): string {
  return new Date().toISOString().split('T')[0];
}

function formatDateDisplay(isoDate: string): string {
  if (!isoDate) return '';
  try {
    const [year, month, day] = isoDate.split('-');
    return `${day}/${month}/${year}`;
  } catch {
    return isoDate;
  }
}

function getGroupDayOfWeek(group: { start_date?: string | null }): number {
  if (!group.start_date) return 0; // Default to Sunday (0) for historical groups
  try {
    const [y, m, d] = group.start_date.split('-').map(Number);
    if (!y || !m || !d) return 0;
    return new Date(y, m - 1, d).getDay();
  } catch {
    return 0;
  }
}

export function RecordWholeWeekModal({
  isOpen,
  onClose,
  onSuccess,
}: RecordWholeWeekModalProps) {
  const { language } = useLanguage();
  // Day of week selection state: 'all' | 0 (Sun) | 1 (Mon) | 2 (Tue) | ... | 6 (Sat)
  const [dayFilter, setDayFilter] = useState<CollectionDayFilter>('all');
  const [selectedDate, setSelectedDate] = useState<string>(getToday);
  const [remarks, setRemarks] = useState<string>('');
  const [showGroupsBreakdown, setShowGroupsBreakdown] = useState<boolean>(false);
  const [showMemberList, setShowMemberList] = useState<boolean>(true);
  const [memberSearch, setMemberSearch] = useState<string>('');
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  // Per-member amount overrides: member_id -> amount string ('' = use default; '0' = skip)
  const [memberAmounts, setMemberAmounts] = useState<Record<string, string>>({});

  // Fetch all active groups that actually have active members to collect from (only when modal is open)
  const { data: rawAllGroups = [] } = useGroups(
    { status: 'Active' },
    { enabled: isOpen },
  );
  const allGroups = useMemo(
    () => rawAllGroups.filter((g) => g.status === 'Active' && (g.member_count ?? 0) > 0),
    [rawAllGroups]
  );
  const { places } = usePlacesRoute({ enabled: isOpen });

  /** Groups that collect on a given day of week (0=Sun..6=Sat). */
  const groupsByDay = useMemo(() => {
    const map: Record<number, typeof allGroups> = {};
    for (const g of allGroups) {
      const dow = getGroupDayOfWeek(g);
      if (!map[dow]) map[dow] = [];
      map[dow].push(g);
    }
    return map;
  }, [allGroups]);

  /** Days that actually have groups, in Sun→Sat order. */
  const activeDays = useMemo(() => {
    return [0, 1, 2, 3, 4, 5, 6].filter((d) => (groupsByDay[d]?.length ?? 0) > 0);
  }, [groupsByDay]);

  const filteredGroupIds = useMemo(() => {
    if (dayFilter === 'all') return undefined; // All groups
    return (groupsByDay[dayFilter as number] ?? []).map((g) => g.id);
  }, [dayFilter, groupsByDay]);

  // Lock body scroll while modal is open
  useEffect(() => {
    if (isOpen) {
      const originalOverflow = document.body.style.overflow;
      document.body.style.overflow = 'hidden';
      return () => {
        document.body.style.overflow = originalOverflow;
      };
    }
  }, [isOpen]);

  // ESC key listener
  useEffect(() => {
    if (!isOpen) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        onClose();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isOpen, onClose]);

  // Live preview query based on selected date & filtered group IDs (lazy: only when modal is open)
  const {
    data: preview,
    isLoading: isPreviewLoading,
  } = useRecordWeekPreview(
    isOpen ? { payment_date: selectedDate, group_ids: filteredGroupIds } : undefined,
    { enabled: isOpen },
  );

  const { mutateAsync: recordWholeWeek, isPending: isSubmitting } = useRecordWholeWeek();

  // Reset states on open or when eligible members change
  useEffect(() => {
    if (isOpen) {
      setErrorMessage(null);
      setShowGroupsBreakdown(false);
      setShowMemberList(true);
      setMemberSearch('');
    }
  }, [isOpen]);

  // Reset member amounts when the preview (eligible member list) changes
  useEffect(() => {
    setMemberAmounts({});
  }, [preview?.business_week, selectedDate, dayFilter]);

  const handleClose = () => {
    setErrorMessage(null);
    setMemberAmounts({});
    setMemberSearch('');
    onClose();
  };

  const handleDayFilterChange = (filter: CollectionDayFilter) => {
    setDayFilter(filter);
    if (filter === 'all') {
      // Keep current date — user can manually choose
    } else {
      // Jump to the nearest occurrence of that weekday
      setSelectedDate(getNearestWeekday(filter as number));
    }
  };

  const updateMemberAmount = useCallback((memberId: string, value: string) => {
    setMemberAmounts((prev) => ({ ...prev, [memberId]: value }));
  }, []);

  const setAllToZero = useCallback(() => {
    if (!preview?.eligible_members) return;
    const zeroes: Record<string, string> = {};
    for (const m of preview.eligible_members) {
      zeroes[m.member_id] = '0';
    }
    setMemberAmounts(zeroes);
  }, [preview?.eligible_members]);

  const resetAllToDefault = useCallback(() => {
    setMemberAmounts({});
  }, []);

  // Computed values considering overrides
  const { effectiveTotal, payingCount, zeroCount, zeroMembers } = useMemo(() => {
    if (!preview?.eligible_members) {
      return {
        effectiveTotal: Number(preview?.total_pending_amount ?? 0),
        payingCount: preview?.eligible_members_count ?? 0,
        zeroCount: 0,
        zeroMembers: [] as { member_name: string; group_name: string }[],
      };
    }
    let total = 0;
    let paying = 0;
    let zeros = 0;
    const zeroList: { member_name: string; group_name: string }[] = [];
    for (const m of preview.eligible_members) {
      const rawOverride = memberAmounts[m.member_id];
      if (rawOverride !== undefined) {
        const overrideAmt = parseFloat(rawOverride);
        if (isNaN(overrideAmt) || overrideAmt <= 0) {
          zeros++;
          zeroList.push({ member_name: m.member_name, group_name: m.group_name });
        } else {
          total += overrideAmt;
          paying++;
        }
      } else {
        // No override — use server next_installment_amount (caps final week to remaining balance)
        const defaultAmt = Number(m.next_installment_amount ?? m.weekly_installment);
        total += defaultAmt;
        paying++;
      }
    }
    return { effectiveTotal: total, payingCount: paying, zeroCount: zeros, zeroMembers: zeroList };
  }, [preview?.eligible_members, memberAmounts]);

  const normalizedSearch = memberSearch.trim().toLowerCase();

  // Group eligible members by group_id, sorted by route & group order, with members sorted in order within each group
  const orderedGroupsWithMembers = useMemo(() => {
    if (!preview?.eligible_members?.length) return [];

    const groupInfoMap = new Map(allGroups.map((g) => [g.id, g]));
    const buckets = new Map<
      string,
      {
        group_id: string;
        group_name: string;
        location?: string | null;
        group_code?: string | null;
        members: EligibleMemberPreview[];
      }
    >();

    for (const m of preview.eligible_members) {
      const groupMeta = groupInfoMap.get(m.group_id);
      let bucket = buckets.get(m.group_id);
      if (!bucket) {
        bucket = {
          group_id: m.group_id,
          group_name: groupMeta?.group_name || m.group_name,
          location: groupMeta?.location ?? m.location,
          group_code: groupMeta?.group_code ?? null,
          members: [],
        };
        buckets.set(m.group_id, bucket);
      }
      bucket.members.push(m);
    }

    const sortedBuckets = sortGroupsByRoute(Array.from(buckets.values()), places);

    for (const bucket of sortedBuckets) {
      bucket.members.sort((a, b) => {
        const codeA = a.member_code?.trim() || '';
        const codeB = b.member_code?.trim() || '';
        if (codeA && codeB) {
          const cmp = codeA.localeCompare(codeB, undefined, {
            numeric: true,
            sensitivity: 'base',
          });
          if (cmp !== 0) return cmp;
        } else if (codeA !== codeB) {
          return codeA ? -1 : 1;
        }
        return a.member_name.localeCompare(b.member_name, undefined, {
          numeric: true,
          sensitivity: 'base',
        });
      });
    }

    return sortedBuckets;
  }, [preview?.eligible_members, allGroups, places]);

  const filteredGroupedMembers = useMemo(() => {
    if (!normalizedSearch) return orderedGroupsWithMembers;

    return orderedGroupsWithMembers
      .map((group) => {
        const groupMatches =
          group.group_name.toLowerCase().includes(normalizedSearch) ||
          (group.location?.toLowerCase().includes(normalizedSearch) ?? false);

        if (groupMatches) {
          return group;
        }

        const matchingMembers = group.members.filter(
          (m) =>
            m.member_name.toLowerCase().includes(normalizedSearch) ||
            (m.member_code?.toLowerCase().includes(normalizedSearch) ?? false)
        );

        if (matchingMembers.length === 0) return null;
        return { ...group, members: matchingMembers };
      })
      .filter((g): g is NonNullable<typeof g> => g !== null);
  }, [orderedGroupsWithMembers, normalizedSearch]);

  const filteredMemberCount = useMemo(() => {
    return filteredGroupedMembers.reduce((sum, g) => sum + g.members.length, 0);
  }, [filteredGroupedMembers]);

  const sortedGroupBreakdown = useMemo(() => {
    if (!preview?.groups?.length) return [];
    const groupInfoMap = new Map(allGroups.map((g) => [g.id, g]));
    return sortGroupsByRoute(
      preview.groups
        .filter((g) => g.pending_members > 0 && Number(g.pending_amount) > 0)
        .map((g) => ({
          ...g,
          group_code: groupInfoMap.get(g.group_id)?.group_code ?? null,
        })),
      places
    );
  }, [preview?.groups, allGroups, places]);

  const handleConfirm = async () => {
    if (!preview) return;
    setErrorMessage(null);

    const eligibleCount = preview.eligible_members_count;
    const dayName = dayFilter === 'all' ? 'the week' : DAY_NAMES[dayFilter as number];
    if (eligibleCount === 0) {
      setErrorMessage(
        `All active members for ${dayName} have already paid their installments for Business Week ${preview.business_week}.`
      );
      return;
    }

    // Build member_overrides: only send entries that differ from default or are explicitly ₹0
    const overrides: Record<string, number> = {};
    let hasOverrides = false;
    if (preview.eligible_members) {
      for (const m of preview.eligible_members) {
        const rawOverride = memberAmounts[m.member_id];
        if (rawOverride !== undefined) {
          const overrideAmt = parseFloat(rawOverride);
          // Send the override regardless (including 0 to signal "skip")
          overrides[m.member_id] = isNaN(overrideAmt) ? 0 : Math.max(0, overrideAmt);
          hasOverrides = true;
        }
      }
    }

    try {
      const dayLabel = dayFilter === 'all' ? '' : DAY_NAMES[dayFilter as number];
      const res = await recordWholeWeek({
        payment_date: selectedDate,
        business_week: preview.business_week,
        group_ids: filteredGroupIds,
        remarks:
          remarks.trim() ||
          `Business Week ${preview.business_week}${dayLabel ? ` ${dayLabel}` : ''} bulk recording (${formatDateDisplay(selectedDate)})`,
        ...(hasOverrides ? { member_overrides: overrides } : {}),
      });

      onSuccess(res);
      handleClose();
    } catch (err: unknown) {
      const error = err as {
        response?: { data?: { message?: string; detail?: string } };
        message?: string;
      };
      const msg =
        error.response?.data?.message ||
        error.response?.data?.detail ||
        error.message ||
        'Failed to record whole week collections.';
      setErrorMessage(msg);
    }
  };

  if (!isOpen) return null;

  const eligibleCount = preview?.eligible_members_count ?? 0;
  const alreadyPaidCount = preview?.already_paid_count ?? 0;

  return createPortal(
    <div
      className="fixed inset-0 z-modal flex items-end sm:items-center justify-center p-0 sm:p-4 bg-secondary-900/60 backdrop-blur-xs animate-in fade-in duration-150"
      role="dialog"
      aria-modal="true"
      aria-labelledby="record-week-modal-title"
      onClick={(e) => {
        if (e.target === e.currentTarget && !isSubmitting) handleClose();
      }}
    >
      <div className="relative w-full max-w-xl rounded-t-2xl sm:rounded-2xl bg-surface shadow-2xl border border-border max-h-[94dvh] sm:max-h-[90dvh] flex flex-col overflow-hidden">
        {/* Header */}
        <div className="flex items-center justify-between border-b border-border px-5 py-4 flex-shrink-0 bg-surface">
          <div className="flex items-center gap-3">
            <div className="h-10 w-10 rounded-xl bg-primary-50 border border-primary-200/60 flex items-center justify-center text-primary-600 flex-shrink-0">
              <Zap className="h-5 w-5" />
            </div>
            <div>
              <h2
                id="record-week-modal-title"
                className="text-base sm:text-lg font-bold text-secondary-900"
              >
                {language === 'ta' ? 'முழு வார வசூல் பதிவு' : 'Record Whole Week Collection'}
              </h2>
              <p className="text-xs text-secondary-500 mt-0.5">
                {language === 'ta'
                  ? 'அனைத்து தகுதியான உறுப்பினர்களுக்கும் ஒரே கிளிக்கில் வசூல் பதிவு'
                  : 'One-click recording for all eligible customers across groups'}
              </p>
            </div>
          </div>
          <button
            onClick={handleClose}
            disabled={isSubmitting}
            className="rounded-lg p-2 text-secondary-400 hover:bg-secondary-100 hover:text-secondary-600 transition-colors min-h-[40px] min-w-[40px] flex items-center justify-center -mr-1"
            aria-label="Close dialog"
          >
            <X className="w-5 h-5" />
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-5 space-y-4">
          {errorMessage && (
            <div className="rounded-xl bg-error-50 p-3.5 text-sm text-error-700 border border-error-200 flex items-start gap-2.5">
              <AlertCircle className="w-5 h-5 flex-shrink-0 text-error-500 mt-0.5" />
              <div className="flex-1 text-xs sm:text-sm">{errorMessage}</div>
            </div>
          )}

          {/* Collection Day Filter Tabs — dynamic, one tab per active weekday */}
          <div className="rounded-xl border border-border bg-surface p-3 space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-xs font-bold uppercase tracking-wider text-secondary-600">
                {language === 'ta' ? 'வசூல் நாள்' : 'Collection Day'}
              </span>
              <span className="text-xs text-secondary-500 font-medium">
                {dayFilter === 'all'
                  ? (language === 'ta' ? `அனைத்து ${allGroups.length} குழுக்கள்` : `All ${allGroups.length} Active Groups`)
                  : `${(groupsByDay[dayFilter as number] ?? []).length} ${language === 'ta' ? DAY_NAMES_TA[dayFilter as number] + ' குழுக்கள்' : DAY_NAMES[dayFilter as number] + ' Groups'}`}
              </span>
            </div>

            {/* Dynamic grid: "All Groups" + one button per active day */}
            <div className={`grid gap-2`} style={{ gridTemplateColumns: `repeat(${Math.min(4, 1 + activeDays.length)}, minmax(0,1fr))` }}>
              {/* All Groups tab */}
              <button
                type="button"
                onClick={() => handleDayFilterChange('all')}
                disabled={isSubmitting}
                className={cn(
                  'flex flex-col items-center justify-center py-2 px-1 rounded-lg border text-xs font-semibold transition-all',
                  dayFilter === 'all'
                    ? 'bg-primary-50 border-primary-500 text-primary-700 shadow-xs ring-1 ring-primary-500'
                    : 'bg-secondary-50/70 border-border text-secondary-700 hover:bg-secondary-100'
                )}
              >
                <span className="text-center leading-tight">{language === 'ta' ? 'அனைத்து குழுக்கள்' : 'All Groups'}</span>
                <span className="text-[11px] font-normal text-secondary-500 mt-0.5">
                  {allGroups.length} {language === 'ta' ? 'குழுக்கள்' : 'groups'}
                </span>
              </button>

              {/* One tab per weekday that has groups */}
              {activeDays.map((dow) => {
                const isActive = dayFilter === dow;
                const count = groupsByDay[dow]?.length ?? 0;
                const name = language === 'ta' ? DAY_NAMES_TA[dow] : DAY_NAMES[dow];
                return (
                  <button
                    key={dow}
                    type="button"
                    onClick={() => handleDayFilterChange(dow)}
                    disabled={isSubmitting}
                    className={cn(
                      'flex flex-col items-center justify-center py-2 px-1 rounded-lg border text-xs font-semibold transition-all',
                      isActive
                        ? 'bg-emerald-50 border-emerald-500 text-emerald-800 shadow-xs ring-1 ring-emerald-500'
                        : 'bg-secondary-50/70 border-border text-secondary-700 hover:bg-secondary-100'
                    )}
                  >
                    <span className="text-center leading-tight">{name}</span>
                    <span className="text-[11px] font-normal text-secondary-500 mt-0.5">
                      {count} {language === 'ta' ? 'குழுக்கள்' : 'groups'}
                    </span>
                  </button>
                );
              })}
            </div>
          </div>

          {/* Date Picker & Quick Day Chips */}
          <div className="rounded-xl border border-border bg-secondary-50/60 p-4 space-y-3">
            <div className="flex items-center justify-between">
              <label
                htmlFor="week-collection-date"
                className="text-xs font-bold uppercase tracking-wider text-secondary-600 flex items-center gap-1.5"
              >
                <Calendar className="w-4 h-4 text-primary-600" />
                Collection Payment Date
              </label>
              <span className="text-xs text-secondary-500 font-medium">
                {preview ? `Business Week ${preview.business_week}` : 'Calculating week...'}
              </span>
            </div>

            <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2">
              <input
                id="week-collection-date"
                type="date"
                value={selectedDate}
                onChange={(e) => setSelectedDate(e.target.value)}
                disabled={isSubmitting}
                className="flex-1 rounded-lg border border-border bg-surface px-3 py-2 text-sm text-secondary-900 shadow-xs focus:border-primary-500 focus:outline-none focus:ring-2 focus:ring-primary-500/20"
              />

              {/* Quick Date Switcher Chips — one per active weekday + Today */}
              <div className="flex items-center gap-1.5 flex-wrap">
                {activeDays.map((dow) => {
                  const nearestDate = getNearestWeekday(dow);
                  const isSelected = dayFilter === dow || selectedDate === nearestDate;
                  return (
                    <button
                      key={dow}
                      type="button"
                      onClick={() => handleDayFilterChange(dow)}
                      className={cn(
                        'px-2.5 py-1.5 text-xs font-semibold rounded-lg border transition-colors',
                        isSelected
                          ? 'bg-primary-600 text-white border-primary-600 shadow-xs'
                          : 'bg-surface text-secondary-700 border-border hover:bg-secondary-100'
                      )}
                    >
                      {language === 'ta' ? DAY_NAMES_TA[dow] : DAY_NAMES[dow]}
                    </button>
                  );
                })}
                <button
                  type="button"
                  onClick={() => setSelectedDate(getToday())}
                  className={cn(
                    'px-2.5 py-1.5 text-xs font-semibold rounded-lg border transition-colors',
                    selectedDate === getToday()
                      ? 'bg-primary-600 text-white border-primary-600 shadow-xs'
                      : 'bg-surface text-secondary-700 border-border hover:bg-secondary-100'
                  )}
                >
                  Today
                </button>
              </div>
            </div>

            {preview && (
              <p className="text-[11px] text-secondary-500">
                Week Date Range: <span className="font-semibold text-secondary-700">{formatDateDisplay(preview.week_start_date)}</span> to <span className="font-semibold text-secondary-700">{formatDateDisplay(preview.week_end_date)}</span>
              </p>
            )}
          </div>

          {/* Collection Amount & Overview Card */}
          <div className="rounded-2xl border border-primary-200/80 bg-gradient-to-br from-primary-50/70 via-surface to-primary-50/30 p-5 shadow-xs">
            <div className="flex items-start justify-between">
              <div>
                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-bold bg-primary-100 text-primary-800">
                  <Sparkles className="w-3 h-3 text-primary-600" />
                  Expected Collection
                </span>
                <div className="mt-2 text-2xl sm:text-3xl font-extrabold text-secondary-900 tracking-tight">
                  {isPreviewLoading ? (
                    <span className="text-secondary-400 text-xl font-normal">Calculating...</span>
                  ) : (
                    formatCurrency(effectiveTotal)
                  )}
                </div>
                <p className="text-xs text-secondary-600 mt-1">
                  {zeroCount > 0
                    ? `${payingCount} paying · ${zeroCount} skipped (₹0)`
                    : `For ${eligibleCount} customer installment${eligibleCount === 1 ? '' : 's'} across ${preview?.groups?.length || 0} groups`}
                </p>
              </div>

              {/* Status Pill */}
              <div className="text-right">
                <span
                  className={cn(
                    'inline-flex items-center px-2.5 py-1 rounded-full text-xs font-semibold',
                    eligibleCount > 0
                      ? 'bg-emerald-100 text-emerald-800 border border-emerald-200'
                      : 'bg-secondary-100 text-secondary-600 border border-secondary-200'
                  )}
                >
                  {eligibleCount > 0 ? `${eligibleCount} Pending` : 'All Recorded'}
                </span>
              </div>
            </div>

            {/* Quick Metrics Bar */}
            <div className="mt-4 pt-3 border-t border-primary-100 grid grid-cols-3 gap-2 text-center">
              <div className="bg-surface/80 rounded-lg p-2 border border-primary-100/60">
                <div className="text-[10px] font-medium text-secondary-500 uppercase">Active Total</div>
                <div className="text-sm font-bold text-secondary-800">
                  {preview?.total_active_members || 0}
                </div>
              </div>
              <div className="bg-surface/80 rounded-lg p-2 border border-primary-100/60">
                <div className="text-[10px] font-medium text-secondary-500 uppercase">To Record</div>
                <div className="text-sm font-bold text-emerald-600">
                  {payingCount}
                </div>
              </div>
              <div className="bg-surface/80 rounded-lg p-2 border border-primary-100/60">
                <div className="text-[10px] font-medium text-secondary-500 uppercase">Already Paid</div>
                <div className="text-sm font-bold text-secondary-600">
                  {alreadyPaidCount}
                </div>
              </div>
            </div>
          </div>

          {/* Remarks input */}
          <div>
            <label
              htmlFor="record-week-remarks"
              className="block text-xs font-bold uppercase tracking-wider text-secondary-600 mb-1"
            >
              Optional Remarks
            </label>
            <input
              id="record-week-remarks"
              type="text"
              placeholder={`e.g. Business Week ${preview?.business_week || ''} payment collection`}
              value={remarks}
              onChange={(e) => setRemarks(e.target.value)}
              disabled={isSubmitting}
              className="w-full rounded-lg border border-border bg-surface px-3 py-2 text-sm text-secondary-900 shadow-xs focus:border-primary-500 focus:outline-none focus:ring-2 focus:ring-primary-500/20"
            />
          </div>

          {/* Per-Member Amount Overrides */}
          {preview?.eligible_members && preview.eligible_members.length > 0 && (
            <div className="rounded-xl border border-border overflow-hidden">
              <button
                type="button"
                onClick={() => setShowMemberList(!showMemberList)}
                className="w-full flex items-center justify-between px-4 py-3 bg-secondary-50/70 hover:bg-secondary-100/70 transition-colors text-left"
              >
                <div className="flex items-center gap-2">
                  <Users className="w-4 h-4 text-secondary-500" />
                  <span className="text-xs font-semibold text-secondary-800">
                    Adjust Member Amounts ({preview.eligible_members.length} eligible)
                  </span>
                  {zeroCount > 0 && (
                    <span className="inline-flex items-center px-1.5 py-0.5 rounded-full text-[10px] font-bold bg-amber-100 text-amber-800 border border-amber-200">
                      {zeroCount} skipped
                    </span>
                  )}
                </div>
                <div className="flex items-center gap-1 text-xs text-secondary-500">
                  <span>{showMemberList ? 'Hide' : 'Show / Edit'}</span>
                  {showMemberList ? (
                    <ChevronUp className="w-4 h-4" />
                  ) : (
                    <ChevronDown className="w-4 h-4" />
                  )}
                </div>
              </button>

              {showMemberList && (
                <div className="bg-surface">
                  {/* Search Customer Input (at top of list) */}
                  <div className="px-3 py-2.5 border-b border-border bg-surface">
                    <div className="relative flex items-center">
                      <Search className="w-4 h-4 text-secondary-400 absolute left-3 pointer-events-none" />
                      <input
                        id="bulk-member-search"
                        type="text"
                        value={memberSearch}
                        onChange={(e) => setMemberSearch(e.target.value)}
                        placeholder={
                          language === 'ta'
                            ? 'வாடிக்கையாளர் பெயர், எண் அல்லது குழு தேடுக...'
                            : 'Search customer name, code, or group...'
                        }
                        aria-label={
                          language === 'ta' ? 'வாடிக்கையாளரைத் தேடு' : 'Search customer'
                        }
                        className="w-full h-9 pl-9 pr-8 rounded-lg border border-border bg-secondary-50/60 text-xs text-secondary-900 placeholder:text-secondary-400 focus:bg-surface focus:border-primary-500 focus:outline-none focus:ring-2 focus:ring-primary-500/20 transition-colors"
                      />
                      {memberSearch && (
                        <button
                          type="button"
                          onClick={() => setMemberSearch('')}
                          className="absolute right-2 p-1 rounded-md text-secondary-400 hover:text-secondary-700 hover:bg-secondary-100 transition-colors"
                          aria-label={language === 'ta' ? 'தேடலை அழி' : 'Clear search'}
                        >
                          <X className="w-3.5 h-3.5" />
                        </button>
                      )}
                    </div>
                    {normalizedSearch && (
                      <p className="mt-1.5 text-[11px] text-secondary-500 px-0.5">
                        {language === 'ta'
                          ? `${filteredGroupedMembers.length} குழுக்களில் ${filteredMemberCount} / ${preview.eligible_members.length} வாடிக்கையாளர்கள்`
                          : `Showing ${filteredMemberCount} of ${preview.eligible_members.length} customers across ${filteredGroupedMembers.length} group${filteredGroupedMembers.length === 1 ? '' : 's'}`}
                      </p>
                    )}
                  </div>

                  {/* Quick Actions */}
                  <div className="flex items-center gap-2 px-4 py-2 border-b border-border bg-secondary-50/50">
                    <span className="text-[11px] text-secondary-500 mr-1">Quick set all to:</span>
                    <button
                      type="button"
                      onClick={resetAllToDefault}
                      className="px-2 py-1 text-[11px] font-semibold rounded-md bg-emerald-100 text-emerald-800 hover:bg-emerald-200 transition-colors"
                    >
                      Default ₹
                    </button>
                    <button
                      type="button"
                      onClick={setAllToZero}
                      className="px-2 py-1 text-[11px] font-semibold rounded-md bg-secondary-100 text-secondary-700 hover:bg-secondary-200 transition-colors"
                    >
                      ₹0 (skip all)
                    </button>
                  </div>

                  <div className="max-h-72 overflow-y-auto">
                    {filteredGroupedMembers.length === 0 ? (
                      <div className="py-8 px-4 text-center space-y-2">
                        <p className="text-xs text-secondary-500">
                          {language === 'ta'
                            ? `"${memberSearch}" க்கு பொருந்தும் வாடிக்கையாளர்கள் இல்லை`
                            : `No customers found matching "${memberSearch}"`}
                        </p>
                        <button
                          type="button"
                          onClick={() => setMemberSearch('')}
                          className="text-xs font-semibold text-primary-600 hover:text-primary-700 underline"
                        >
                          {language === 'ta' ? 'தேடலை அழி' : 'Clear search'}
                        </button>
                      </div>
                    ) : (
                      filteredGroupedMembers.map((group, groupIdx) => {
                        const groupTotal = group.members.reduce((sum, m) => {
                          const raw = memberAmounts[m.member_id];
                          if (raw !== undefined) {
                            const val = parseFloat(raw);
                            return sum + (isNaN(val) || val <= 0 ? 0 : val);
                          }
                          return sum + Number(m.next_installment_amount ?? m.weekly_installment);
                        }, 0);

                        return (
                          <div key={group.group_id}>
                            {/* Sticky Group Header */}
                            <div
                              className={cn(
                                'sticky top-0 z-10 flex items-center justify-between gap-2 px-4 py-2 bg-secondary-100/95 backdrop-blur-xs border-b border-border',
                                groupIdx > 0 && 'border-t'
                              )}
                            >
                              <div className="flex items-center gap-2 min-w-0">
                                <span className="inline-flex items-center justify-center min-w-[20px] h-5 px-1 rounded bg-primary-100 text-primary-700 font-mono text-[10px] font-bold flex-shrink-0">
                                  {groupIdx + 1}
                                </span>
                                <span className="text-xs font-bold text-secondary-900 truncate">
                                  {group.group_name}
                                </span>
                                {group.location && group.location !== group.group_name && (
                                  <span className="text-[11px] text-secondary-500 truncate">
                                    · {group.location}
                                  </span>
                                )}
                              </div>
                              <div className="flex items-center gap-2 flex-shrink-0">
                                <span className="inline-flex items-center px-1.5 py-0.5 rounded-full text-[10px] font-semibold bg-surface text-secondary-600 border border-border">
                                  {group.members.length}
                                </span>
                                <span className="text-[11px] font-bold text-secondary-800 font-mono">
                                  {formatCurrency(groupTotal)}
                                </span>
                              </div>
                            </div>

                            {/* Group's Ordered Members */}
                            <div className="divide-y divide-border">
                              {group.members.map((m: EligibleMemberPreview) => {
                                const rawAmt = memberAmounts[m.member_id];
                                const defaultDue = Number(m.next_installment_amount ?? m.weekly_installment);
                                const remainingCap = m.remaining_amount != null ? Number(m.remaining_amount) : undefined;
                                const displayAmt =
                                  rawAmt !== undefined ? rawAmt : String(defaultDue);
                                const parsedAmt = parseFloat(displayAmt);
                                const isZero = !isNaN(parsedAmt) && parsedAmt <= 0;
                                const isOverridden = rawAmt !== undefined;
                                const isExceedingRemaining =
                                  remainingCap !== undefined && !isNaN(parsedAmt) && parsedAmt > remainingCap;
                                const isPartial =
                                  !isNaN(parsedAmt) &&
                                  parsedAmt > 0 &&
                                  parsedAmt < defaultDue;

                                return (
                                  <div
                                    key={m.member_id}
                                    className={cn(
                                      'flex items-center justify-between px-4 py-2 text-xs transition-colors',
                                      isZero
                                        ? 'bg-secondary-50 opacity-60'
                                        : isOverridden
                                        ? 'bg-amber-50/50'
                                        : 'hover:bg-secondary-50/50'
                                    )}
                                  >
                                    <div className="min-w-0 flex-1 pr-3">
                                      <div className="flex items-center gap-1.5 flex-wrap">
                                        {m.member_code && (
                                          <span className="font-mono text-[10px] font-bold px-1.5 py-0.5 rounded bg-secondary-100 text-secondary-600">
                                            {m.member_code}
                                          </span>
                                        )}
                                        <span
                                          className={cn(
                                            'font-semibold truncate',
                                            isZero ? 'line-through text-secondary-400' : 'text-secondary-900'
                                          )}
                                        >
                                          {m.member_name}
                                        </span>
                                        {m.is_final_installment && !isZero && (
                                          <span className="text-[10px] px-1 py-0.5 rounded bg-emerald-100 text-emerald-800 font-semibold">
                                            final
                                          </span>
                                        )}
                                        {isExceedingRemaining && (
                                          <span className="text-[10px] text-error-700 font-semibold">
                                            max ₹{remainingCap}
                                          </span>
                                        )}
                                        {isZero && (
                                          <span className="text-[10px] text-secondary-400 font-medium">
                                            skipped
                                          </span>
                                        )}
                                        {isPartial && (
                                          <span className="text-[10px] text-amber-700 font-semibold">
                                            partial
                                          </span>
                                        )}
                                      </div>
                                    </div>

                                    <div className="flex items-center gap-1.5 flex-shrink-0">
                                      <span className="text-[11px] text-secondary-400">₹</span>
                                      <input
                                        type="number"
                                        step="10"
                                        min="0"
                                        value={displayAmt}
                                        onChange={(e) => updateMemberAmount(m.member_id, e.target.value)}
                                        className={cn(
                                          'w-24 h-7 px-2 text-right font-mono font-bold text-xs border rounded-lg focus:ring-1 focus:ring-primary-500 focus:outline-none',
                                          isZero
                                            ? 'border-secondary-200 bg-secondary-50 text-secondary-400'
                                            : isOverridden
                                            ? 'border-amber-300 bg-amber-50 text-amber-900'
                                            : 'border-border bg-surface text-secondary-900'
                                        )}
                                      />
                                    </div>
                                  </div>
                                );
                              })}
                            </div>
                          </div>
                        );
                      })
                    )}
                  </div>
                </div>
              )}
            </div>
          )}

          {/* Collapsible Group Breakdown */}
          {sortedGroupBreakdown.length > 0 && (
            <div className="rounded-xl border border-border overflow-hidden">
              <button
                type="button"
                onClick={() => setShowGroupsBreakdown(!showGroupsBreakdown)}
                className="w-full flex items-center justify-between px-4 py-3 bg-secondary-50/70 hover:bg-secondary-100/70 transition-colors text-left"
              >
                <div className="flex items-center gap-2">
                  <Layers className="w-4 h-4 text-secondary-500" />
                  <span className="text-xs font-semibold text-secondary-800">
                    Group Breakdown ({sortedGroupBreakdown.length} Groups)
                  </span>
                </div>
                <div className="flex items-center gap-1 text-xs text-secondary-500">
                  <span>{showGroupsBreakdown ? 'Hide' : 'View Details'}</span>
                  {showGroupsBreakdown ? (
                    <ChevronUp className="w-4 h-4" />
                  ) : (
                    <ChevronDown className="w-4 h-4" />
                  )}
                </div>
              </button>

              {showGroupsBreakdown && (
                <div className="max-h-56 overflow-y-auto divide-y divide-border bg-surface p-2">
                  {sortedGroupBreakdown.map((g) => (
                    <div
                      key={g.group_id}
                      className="py-2 px-3 flex items-center justify-between text-xs hover:bg-secondary-50/60 rounded-lg transition-colors"
                    >
                      <div className="min-w-0 pr-2">
                        <p className="font-semibold text-secondary-900 truncate">
                          {g.group_name}
                        </p>
                        <p className="text-[11px] text-secondary-500">
                          {g.location ? `${g.location} · ` : ''}
                          {g.pending_members} / {g.active_members} members pending
                        </p>
                      </div>
                      <div className="text-right flex-shrink-0">
                        <p className="font-bold text-secondary-900">
                          {formatCurrency(Number(g.pending_amount))}
                        </p>
                        <p className="text-[10px] text-secondary-500">
                          @ ₹{Number(g.weekly_installment)}/wk
                        </p>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Pre-submission Zero-Payment Alert */}
          {zeroCount > 0 && (
            <div className="rounded-xl bg-amber-50 border border-amber-200/80 p-3 text-xs text-amber-900 space-y-1.5">
              <div className="flex items-center gap-1.5 font-semibold text-amber-800">
                <AlertCircle className="w-4 h-4 text-amber-600 flex-shrink-0" />
                <span>
                  {language === 'ta'
                    ? `${zeroCount} வாடிக்கையாளர்(கள்) ₹0 என அமைக்கப்பட்டுள்ளனர் — வசூல் தவிர்க்கப்படும்`
                    : `${zeroCount} customer(s) set to ₹0 — will be skipped`}
                </span>
              </div>
              <div className="text-[11px] text-amber-800">
                <span className="font-medium">
                  {language === 'ta' ? 'தவிர்க்கப்படும் உறுப்பினர்கள்' : 'Skipped members'}:
                </span>{' '}
                {zeroMembers.map((m) => `${m.member_name} (${m.group_name})`).join(', ')}
              </div>
              <div className="text-[10px] text-amber-700 italic">
                {language === 'ta'
                  ? 'இவர்களுக்கு ₹0 வசூல் பதிவு செய்யப்படாது, தவணை வாரம் நிலுவையிலேயே இருக்கும்.'
                  : 'Zero-payment rule preserved: No collection rows created; their installment week remains pending.'}
              </div>
            </div>
          )}

          {/* Safety Notice */}
          <div className="rounded-xl bg-amber-50/70 border border-amber-200/80 p-3 flex items-start gap-2.5 text-xs text-amber-800">
            <Clock className="w-4 h-4 text-amber-600 flex-shrink-0 mt-0.5" />
            <p>
              Each customer's payment advances their sequential installment week automatically.
              Set any amount to <strong>₹0</strong> to skip that customer — no record is created and their week number stays pending.
              Customers who already paid for this business week will be safely skipped.
            </p>
          </div>
        </div>

        {/* Footer */}
        <div className="flex items-center justify-end gap-3 px-5 py-4 border-t border-border bg-surface flex-shrink-0 pb-[max(1rem,env(safe-area-inset-bottom,0px))]">
          <Button
            type="button"
            variant="outline"
            onClick={handleClose}
            disabled={isSubmitting}
            className="min-h-[44px] px-4"
          >
            {language === 'ta' ? 'ரத்து' : 'Cancel'}
          </Button>

          <Button
            type="button"
            variant="primary"
            onClick={handleConfirm}
            isLoading={isSubmitting}
            disabled={isPreviewLoading || (eligibleCount === 0) || (payingCount === 0 && eligibleCount > 0)}
            className="min-h-[44px] flex-1 sm:flex-initial px-6 font-semibold shadow-sm"
            leftIcon={<Zap className="w-4 h-4" />}
          >
            {isSubmitting
              ? (language === 'ta' ? 'பதிவு செய்கிறது...' : 'Recording...')
              : payingCount === 0 && eligibleCount > 0
              ? 'All Members Set to ₹0'
              : eligibleCount === 0
              ? (language === 'ta' ? 'அனைத்தும் ஏற்கனவே பதிவு செய்யப்பட்டன' : 'All Already Recorded')
              : dayFilter === 'all'
              ? (language === 'ta' ? `முழு வார வசூலை பதிவு செய் (${formatCurrency(effectiveTotal)})` : `Record Week Collections (${formatCurrency(effectiveTotal)})`)
              : (language === 'ta'
                  ? `${DAY_NAMES_TA[dayFilter as number]} வசூலை பதிவு செய் (${formatCurrency(effectiveTotal)})`
                  : `Record ${DAY_NAMES[dayFilter as number]} Collections (${formatCurrency(effectiveTotal)})`)}
          </Button>
        </div>
      </div>
    </div>,
    document.body
  );
}
