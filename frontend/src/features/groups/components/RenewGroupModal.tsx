import { useEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  AlertTriangle,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Plus,
  RefreshCw,
  Search,
  Trash2,
  UserPlus,
  Users,
  Wallet,
  X,
} from 'lucide-react';
import { Button } from '@/components/ui/Button';
import { Input } from '@/components/ui/Input';
import { useSchemes } from '@/features/schemes/hooks/useSchemes';
import { useLanguage } from '@/i18n';
import { formatCurrency } from '@/utils/format';
import { groupApi } from '../api/groupApi';
import {
  useDefaultRenewalPreview,
  useEligibleCustomers,
  useRenewGroup,
} from '../hooks/useGroups';
import type {
  EligibleCustomerItem,
  Group,
  GroupFundingSource,
  RecycledSubType,
  RenewalConfirmResponse,
  RenewalParticipantInput,
  RenewalPreviewResponse,
} from '../types';
import type { ApiError } from '@/types/common';

interface RenewGroupModalProps {
  group: Group | null;
  isOpen: boolean;
  onClose: () => void;
  onSuccess?: (result: RenewalConfirmResponse) => void;
}

interface NewMemberDraft {
  key: string;
  member_name: string;
  phone_number: string;
  address: string;
  nominee: string;
}

function generateIdempotencyKey(groupId: string): string {
  const rand =
    typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(36).slice(2, 12)}`;
  return `renew-${groupId.slice(0, 8)}-${rand}`;
}

function getTodayIso(): string {
  const d = new Date();
  const istMs = d.getTime() + 5.5 * 60 * 60 * 1000;
  return new Date(istMs).toISOString().slice(0, 10);
}

export function RenewGroupModal({
  group,
  isOpen,
  onClose,
  onSuccess,
}: RenewGroupModalProps) {
  const { language } = useLanguage();
  const ta = language === 'ta';
  const groupId = group?.id || '';

  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [selectedMemberIds, setSelectedMemberIds] = useState<string[]>([]);
  const [selectedCrossGroup, setSelectedCrossGroup] = useState<EligibleCustomerItem[]>([]);
  const [newMembers, setNewMembers] = useState<NewMemberDraft[]>([]);
  const [showAddCustomer, setShowAddCustomer] = useState(false);
  const [customerSearch, setCustomerSearch] = useState('');
  const [newDraft, setNewDraft] = useState({ member_name: '', phone_number: '', address: '', nominee: '' });

  // Step 2: Terms & Funding
  const [schemeId, setSchemeId] = useState('');
  const [startDate, setStartDate] = useState(getTodayIso);
  const [disbursementDate, setDisbursementDate] = useState(getTodayIso);
  const [weeklyInstallment, setWeeklyInstallment] = useState('');
  const [fundingSource, setFundingSource] = useState<GroupFundingSource>('Recycled Collections');
  const [recycledSubType, setRecycledSubType] = useState<RecycledSubType>('Fully Recycled');
  const [ownerInvAmount, setOwnerInvAmount] = useState('0');
  const [remarks, setRemarks] = useState('');

  // Step 3: Authoritative server preview & idempotency
  const [preview, setPreview] = useState<RenewalPreviewResponse | null>(null);
  const [isLoadingPreview, setIsLoadingPreview] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [idempotencyKey, setIdempotencyKey] = useState('');

  const { data: defaultPreview, isLoading: isDefaultLoading } = useDefaultRenewalPreview(
    groupId,
    isOpen && Boolean(groupId),
  );
  const { data: schemes = [] } = useSchemes();
  const activeSchemes = useMemo(() => schemes.filter((s) => s.status === 'Active'), [schemes]);
  const { data: eligibleCustomers = [] } = useEligibleCustomers(
    customerSearch,
    groupId,
    isOpen && showAddCustomer,
  );
  const { mutateAsync: renewGroup, isPending: isSubmitting } = useRenewGroup();

  // Initialize state when modal opens
  useEffect(() => {
    if (!isOpen || !group) return;
    setStep(1);
    setErrorMsg(null);
    setPreview(null);
    setSelectedCrossGroup([]);
    setNewMembers([]);
    setShowAddCustomer(false);
    setCustomerSearch('');
    setNewDraft({ member_name: '', phone_number: '', address: '', nominee: '' });
    setStartDate(getTodayIso());
    setDisbursementDate(getTodayIso());
    setFundingSource('Recycled Collections');
    setRecycledSubType('Fully Recycled');
    setOwnerInvAmount('0');
    setRemarks('');
    setIdempotencyKey(generateIdempotencyKey(group.id));
  }, [isOpen, group]);

  // Preselect eligible previous-round members & default scheme
  useEffect(() => {
    if (!defaultPreview || !isOpen) return;
    setSelectedMemberIds(
      defaultPreview.previous_members.filter((m) => m.is_eligible).map((m) => m.member_id),
    );
    if (defaultPreview.scheme_id) {
      setSchemeId(String(defaultPreview.scheme_id));
      setWeeklyInstallment(String(defaultPreview.scheme_weekly_installment || ''));
    }
  }, [defaultPreview, isOpen]);

  // Body scroll lock & ESC
  useEffect(() => {
    if (!isOpen) return;
    const orig = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !isSubmitting) onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => {
      document.body.style.overflow = orig;
      window.removeEventListener('keydown', onKey);
    };
  }, [isOpen, isSubmitting, onClose]);

  const selectedScheme = useMemo(
    () => activeSchemes.find((s) => s.id === schemeId),
    [activeSchemes, schemeId],
  );

  const participantsPayload: RenewalParticipantInput[] = useMemo(() => {
    const prevMap = new Map(
      (defaultPreview?.previous_members || []).map((m) => [m.member_id, m]),
    );
    const items: RenewalParticipantInput[] = [];
    for (const mid of selectedMemberIds) {
      const pm = prevMap.get(mid);
      items.push({ member_id: mid, customer_id: pm?.customer_id || undefined });
    }
    for (const cg of selectedCrossGroup) {
      items.push({ customer_id: cg.customer_id });
    }
    for (const nm of newMembers) {
      items.push({
        member_name: nm.member_name.trim(),
        phone_number: nm.phone_number.trim(),
        address: nm.address.trim(),
        nominee: nm.nominee.trim() || undefined,
      });
    }
    return items;
  }, [selectedMemberIds, selectedCrossGroup, newMembers, defaultPreview]);

  if (!isOpen || !group) return null;

  const totalSelected = participantsPayload.length;

  const togglePrevMember = (mid: string) => {
    setSelectedMemberIds((prev) =>
      prev.includes(mid) ? prev.filter((id) => id !== mid) : [...prev, mid],
    );
  };

  const addCrossGroupCustomer = (item: EligibleCustomerItem) => {
    if (!item.is_eligible) return;
    if (selectedCrossGroup.some((c) => c.customer_id === item.customer_id)) return;
    if (
      (defaultPreview?.previous_members || []).some(
        (m) => m.customer_id && m.customer_id === item.customer_id,
      )
    ) {
      return;
    }
    setSelectedCrossGroup((prev) => [...prev, item]);
  };

  const handleAddNewMember = () => {
    const name = newDraft.member_name.trim();
    const phone = newDraft.phone_number.trim();
    const addr = newDraft.address.trim();
    if (!name || !/^\d{10}$/.test(phone) || !addr) {
      setErrorMsg(
        ta
          ? 'புதிய உறுப்பினருக்கு பெயர், 10 இலக்க தொலைபேசி எண் மற்றும் முகவரி தேவை.'
          : 'New member requires name, 10-digit phone number, and address.',
      );
      return;
    }
    setErrorMsg(null);
    setNewMembers((prev) => [
      ...prev,
      {
        key: `new-${Date.now()}-${prev.length}`,
        member_name: name,
        phone_number: phone,
        address: addr,
        nominee: newDraft.nominee.trim(),
      },
    ]);
    setNewDraft({ member_name: '', phone_number: '', address: '', nominee: '' });
  };

  const loadServerPreview = async () => {
    setErrorMsg(null);
    if (participantsPayload.length === 0) {
      setErrorMsg(
        ta ? 'குறைந்தது ஒரு உறுப்பினரையாவது தேர்ந்தெடுக்கவும்.' : 'Select at least one member.',
      );
      return;
    }
    if (!schemeId || !startDate) {
      setErrorMsg(
        ta ? 'திட்டம் மற்றும் தொடக்க தேதியைத் தேர்ந்தெடுக்கவும்.' : 'Select scheme and start date.',
      );
      return;
    }
    const requiresExplicitOwnerCash =
      fundingSource === 'Additional Investment' ||
      (fundingSource === 'Recycled Collections' && recycledSubType === 'Recycled + Owner Investment');
    const numericOwnerAmt = Number(ownerInvAmount || 0);
    if (requiresExplicitOwnerCash && (!Number.isFinite(numericOwnerAmt) || numericOwnerAmt <= 0)) {
      setErrorMsg(
        ta
          ? 'உறுதிசெய்யப்பட்ட புதிய உரிமையாளர் முதலீட்டுத் தொகையை (> ₹0) உள்ளிடவும். தானியங்கி கணக்கீடு அனுமதிக்கப்படாது.'
          : 'Enter the explicitly confirmed genuinely new owner investment amount (> ₹0). Automatic default investment is not allowed.',
      );
      return;
    }
    setIsLoadingPreview(true);
    try {
      const res = await groupApi.calculateRenewalPreview({
        groupId: group.id,
        payload: {
          scheme_id: schemeId,
          start_date: startDate,
          disbursement_date: disbursementDate || startDate,
          weekly_installment: weeklyInstallment ? Number(weeklyInstallment) : undefined,
          funding_source: fundingSource,
          recycled_sub_type: fundingSource === 'Recycled Collections' ? recycledSubType : 'Fully Recycled',
          owner_investment_amount:
            fundingSource === 'Recycled Collections' && recycledSubType === 'Fully Recycled'
              ? 0
              : Number(ownerInvAmount || 0),
          remarks: remarks.trim() || undefined,
          participants: participantsPayload,
        },
      });
      setPreview(res);
      // Fresh idempotency key for each new reviewed configuration
      setIdempotencyKey(generateIdempotencyKey(group.id));
      setStep(3);
    } catch (err: unknown) {
      const apiErr = err as ApiError;
      setErrorMsg(apiErr.message || (ta ? 'முன்னோட்ட கணக்கீட்டில் பிழை' : 'Failed to calculate preview.'));
    } finally {
      setIsLoadingPreview(false);
    }
  };

  const handleConfirmRenewal = async () => {
    if (!preview || !preview.can_confirm) return;
    setErrorMsg(null);
    try {
      const result = await renewGroup({
        groupId: group.id,
        idempotencyKey,
        payload: {
          scheme_id: schemeId,
          start_date: startDate,
          disbursement_date: disbursementDate || startDate,
          weekly_installment: weeklyInstallment ? Number(weeklyInstallment) : undefined,
          funding_source: fundingSource,
          recycled_sub_type: fundingSource === 'Recycled Collections' ? recycledSubType : 'Fully Recycled',
          owner_investment_amount:
            fundingSource === 'Recycled Collections' && recycledSubType === 'Fully Recycled'
              ? 0
              : Number(ownerInvAmount || 0),
          remarks: remarks.trim() || undefined,
          participants: participantsPayload,
        },
      });
      onSuccess?.(result);
      onClose();
    } catch (err: unknown) {
      const apiErr = err as ApiError;
      setErrorMsg(
        apiErr.message ||
          (ta ? 'கடன் புதுப்பிப்பு தோல்வியடைந்தது.' : 'Group renewal failed and was rolled back.'),
      );
      // Refresh preview immediately so cash shortfall/state is accurate
      void loadServerPreview();
    }
  };

  return createPortal(
    <div
      className="fixed inset-0 z-modal flex items-end sm:items-center justify-center p-0 sm:p-4 bg-secondary-900/60 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      onClick={(e) => {
        if (e.target === e.currentTarget && !isSubmitting) onClose();
      }}
    >
      <div className="flex flex-col w-full sm:max-w-2xl max-h-[94dvh] sm:max-h-[90dvh] rounded-t-2xl sm:rounded-2xl bg-surface shadow-2xl border border-border overflow-hidden">
        {/* Header */}
        <div className="flex items-center justify-between px-5 py-3.5 border-b border-border bg-surface shrink-0">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <RefreshCw className="h-4 w-4 text-primary-600 shrink-0" />
              <h2 className="text-base font-bold text-secondary-900 truncate">
                {ta ? 'குழு கடன் புதுப்பிப்பு' : 'Renew Group Loan'} — {group.group_name}
              </h2>
            </div>
            <p className="text-xs text-secondary-500 mt-0.5">
              {ta
                ? `சுற்று ${(defaultPreview?.current_round_number ?? group.current_round_number ?? 1) + 1} • படி ${step} / 3`
                : `Round ${(defaultPreview?.current_round_number ?? group.current_round_number ?? 1) + 1} • Step ${step} of 3`}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={isSubmitting}
            className="rounded-lg p-1.5 text-secondary-400 hover:bg-secondary-100 hover:text-secondary-600"
            aria-label="Close"
          >
            <X className="w-5 h-5" />
          </button>
        </div>

        {/* Stepper pills */}
        <div className="grid grid-cols-3 gap-1.5 px-4 sm:px-5 py-2.5 bg-secondary-50/70 border-b border-border text-[11px] sm:text-xs font-semibold shrink-0">
          {[
            {
              n: 1,
              short: ta ? '1. நபர்கள்' : '1. Members',
              full: ta ? '1. உறுப்பினர்கள்' : '1. Members',
            },
            {
              n: 2,
              short: ta ? '2. திட்டம்' : '2. Terms',
              full: ta ? '2. திட்டம் & நிதி' : '2. Terms & Funding',
            },
            {
              n: 3,
              short: ta ? '3. உறுதி' : '3. Preview',
              full: ta ? '3. முன்னோட்டம்' : '3. Preview & Confirm',
            },
          ].map((s) => (
            <div
              key={s.n}
              className={`rounded-lg px-2 py-1.5 text-center leading-tight whitespace-nowrap ${
                step === s.n
                  ? 'bg-primary-600 text-white shadow-xs'
                  : step > s.n
                    ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                    : 'bg-surface text-secondary-500 border border-border'
              }`}
            >
              <span className="sm:hidden">{s.short}</span>
              <span className="hidden sm:inline">{s.full}</span>
            </div>
          ))}
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto px-5 py-4 space-y-4">
          {defaultPreview?.renewal_feature_enabled === false && (
            <div className="rounded-xl border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900 flex items-start gap-2">
              <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5 text-amber-600" />
              <span>
                {ta
                  ? 'குழு கடன் புதுப்பிப்பு தற்போது பராமரிப்பு கட்டுப்பாட்டால் (rollout gate) நிறுத்தப்பட்டுள்ளது.'
                  : 'Group Loan Renewal is currently paused by the rollout gate (settings.renewal_feature_enabled).'}
              </span>
            </div>
          )}
          {errorMsg && (
            <div className="rounded-xl border border-error-200 bg-error-50 p-3 text-xs text-error-700 flex items-start gap-2">
              <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
              <span>{errorMsg}</span>
            </div>
          )}

          {isDefaultLoading ? (
            <div className="py-10 text-center text-sm text-secondary-500">
              {ta ? 'குழு மற்றும் உறுப்பினர் விவரங்கள் ஏற்றப்படுகின்றன...' : 'Loading group and member eligibility...'}
            </div>
          ) : step === 1 ? (
            <>
              <div className="flex items-center justify-between">
                <div className="text-xs font-semibold text-secondary-700 flex items-center gap-1.5">
                  <Users className="h-4 w-4 text-primary-600" />
                  <span>
                    {ta
                      ? `முந்தைய சுற்று உறுப்பினர்கள் (${selectedMemberIds.length} / ${defaultPreview?.previous_members.length ?? 0} தேர்வு)`
                      : `Previous Round Members (${selectedMemberIds.length} / ${defaultPreview?.previous_members.length ?? 0} selected)`}
                  </span>
                </div>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  leftIcon={<UserPlus className="h-3.5 w-3.5" />}
                  onClick={() => setShowAddCustomer((v) => !v)}
                >
                  {ta ? 'சேர் / புதியவர்' : 'Add / New'}
                </Button>
              </div>

              {/* Previous Round Checkboxes */}
              <div className="space-y-1.5">
                {(defaultPreview?.previous_members || []).map((m) => {
                  const checked = selectedMemberIds.includes(m.member_id);
                  return (
                    <label
                      key={m.member_id}
                      className={`flex items-start gap-3 p-3 rounded-xl border text-xs cursor-pointer transition-colors ${
                        !m.is_eligible
                          ? 'bg-secondary-50 border-border opacity-60 cursor-not-allowed'
                          : checked
                            ? 'bg-primary-50/50 border-primary-300'
                            : 'bg-surface border-border hover:bg-secondary-50/50'
                      }`}
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        disabled={!m.is_eligible}
                        onChange={() => togglePrevMember(m.member_id)}
                        className="mt-0.5 h-4 w-4 accent-primary-600"
                      />
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-2 flex-wrap">
                          <span className="font-semibold text-secondary-900">{m.member_name}</span>
                          {m.member_code && (
                            <span className="text-[10px] font-mono bg-secondary-100 px-1.5 py-0.5 rounded text-secondary-600">
                              {m.member_code}
                            </span>
                          )}
                          <span className="text-[10px] px-1.5 py-0.5 rounded bg-secondary-100 text-secondary-600">
                            {m.previous_round_status || m.previous_status}
                          </span>
                        </div>
                        <div className="text-[11px] text-secondary-500 mt-0.5 font-mono">
                          {m.phone_number} • {ta ? 'கடந்த வசூல்' : 'Paid'}: {formatCurrency(Number(m.previous_paid_amount))}
                        </div>
                        {m.ineligibility_reason && (
                          <div className="text-[11px] text-error-600 mt-0.5">{m.ineligibility_reason}</div>
                        )}
                      </div>
                    </label>
                  );
                })}
              </div>

              {/* Added cross-group & new members */}
              {(selectedCrossGroup.length > 0 || newMembers.length > 0) && (
                <div className="space-y-1.5 pt-2 border-t border-border">
                  <div className="text-[11px] font-semibold uppercase tracking-wider text-secondary-500">
                    {ta ? 'கூடுதலாக சேர்க்கப்பட்டவர்கள்' : 'Added Participants'}
                  </div>
                  {selectedCrossGroup.map((cg) => (
                    <div
                      key={cg.customer_id}
                      className="flex items-center justify-between gap-2 rounded-lg border border-cyan-200 bg-cyan-50/50 px-3 py-2 text-xs"
                    >
                      <div className="min-w-0">
                        <span className="font-semibold text-secondary-900">{cg.member_name}</span>{' '}
                        <span className="text-[10px] text-cyan-800">({cg.last_group_name})</span>
                      </div>
                      <button
                        type="button"
                        onClick={() =>
                          setSelectedCrossGroup((prev) => prev.filter((x) => x.customer_id !== cg.customer_id))
                        }
                        className="text-secondary-400 hover:text-error-600"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  ))}
                  {newMembers.map((nm) => (
                    <div
                      key={nm.key}
                      className="flex items-center justify-between gap-2 rounded-lg border border-emerald-200 bg-emerald-50/50 px-3 py-2 text-xs"
                    >
                      <div className="min-w-0">
                        <span className="font-semibold text-secondary-900">{nm.member_name}</span>{' '}
                        <span className="text-[10px] font-mono text-emerald-800">({nm.phone_number} • {ta ? 'புதியவர்' : 'New'})</span>
                      </div>
                      <button
                        type="button"
                        onClick={() => setNewMembers((prev) => prev.filter((x) => x.key !== nm.key))}
                        className="text-secondary-400 hover:text-error-600"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  ))}
                </div>
              )}

              {/* Add Existing Customer / Brand New Profile Panel */}
              {showAddCustomer && (
                <div className="rounded-xl border border-primary-200 bg-primary-50/30 p-3.5 space-y-3">
                  <div className="text-xs font-bold text-secondary-900">
                    {ta ? 'மற்ற குழு வாடிக்கையாளரைத் தேடு' : 'Search Existing Eligible Customer'}
                  </div>
                  <Input
                    id="renew-cust-search"
                    placeholder={ta ? 'பெயர், எண், குறியீடு...' : 'Search by name, phone, code...'}
                    value={customerSearch}
                    onChange={(e) => setCustomerSearch(e.target.value)}
                    leftElement={<Search className="h-4 w-4" />}
                  />
                  {customerSearch.trim().length > 0 && (
                    <div className="max-h-36 overflow-y-auto space-y-1">
                      {eligibleCustomers.slice(0, 10).map((ec) => (
                        <div
                          key={ec.customer_id}
                          className="flex items-center justify-between gap-2 rounded-lg bg-surface border border-border px-2.5 py-1.5 text-xs"
                        >
                          <div className="min-w-0">
                            <span className="font-semibold text-secondary-900">{ec.member_name}</span>{' '}
                            <span className="text-[10px] font-mono text-secondary-500">{ec.phone_number}</span>
                            <div className="text-[10px] text-secondary-500 truncate">
                              {ec.member_code} • {ec.last_group_name} ({ec.last_status})
                            </div>
                          </div>
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            disabled={!ec.is_eligible}
                            onClick={() => addCrossGroupCustomer(ec)}
                          >
                            {ec.is_eligible ? (ta ? 'சேர்' : 'Add') : ta ? 'செயலில்' : 'Active Loan'}
                          </Button>
                        </div>
                      ))}
                    </div>
                  )}

                  <div className="pt-2 border-t border-primary-200/60 space-y-2">
                    <div className="text-xs font-bold text-secondary-900">
                      {ta ? 'அல்லது புதிய வாடிக்கையாளர் சேர்க்க' : 'Or Create New Customer Profile'}
                    </div>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                      <Input
                        id="renew-new-name"
                        placeholder={ta ? 'பெயர் *' : 'Full Name *'}
                        value={newDraft.member_name}
                        onChange={(e) => setNewDraft((d) => ({ ...d, member_name: e.target.value }))}
                      />
                      <Input
                        id="renew-new-phone"
                        placeholder={ta ? '10 இலக்க எண் *' : '10-digit Phone *'}
                        value={newDraft.phone_number}
                        onChange={(e) => setNewDraft((d) => ({ ...d, phone_number: e.target.value }))}
                      />
                      <Input
                        id="renew-new-addr"
                        placeholder={ta ? 'முகவரி *' : 'Address *'}
                        value={newDraft.address}
                        onChange={(e) => setNewDraft((d) => ({ ...d, address: e.target.value }))}
                      />
                      <Input
                        id="renew-new-nominee"
                        placeholder={ta ? 'நாமினி (விருப்பம்)' : 'Nominee (Optional)'}
                        value={newDraft.nominee}
                        onChange={(e) => setNewDraft((d) => ({ ...d, nominee: e.target.value }))}
                      />
                    </div>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      leftIcon={<Plus className="h-3.5 w-3.5" />}
                      onClick={handleAddNewMember}
                    >
                      {ta ? 'புதியவரைப் பட்டியலில் சேர்' : 'Add New Member'}
                    </Button>
                  </div>
                </div>
              )}
            </>
          ) : step === 2 ? (
            <div className="space-y-4">
              {/* Scheme */}
              <div className="flex flex-col gap-1.5">
                <label className="text-sm font-medium text-secondary-900">
                  {ta ? 'புதிய சுற்று கடன் திட்டம் *' : 'Scheme for Renewed Round *'}
                </label>
                <select
                  value={schemeId}
                  onChange={(e) => {
                    const nextId = e.target.value;
                    setSchemeId(nextId);
                    const s = activeSchemes.find((x) => x.id === nextId);
                    if (s) setWeeklyInstallment(String(s.weekly_installment));
                  }}
                  className="w-full h-10 px-3 rounded-lg border border-border bg-surface text-sm text-secondary-900"
                >
                  <option value="">{ta ? 'திட்டத்தைத் தேர்ந்தெடுக்கவும்...' : 'Select scheme...'}</option>
                  {activeSchemes.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.scheme_name} — {formatCurrency(Number(s.loan_amount))} ({formatCurrency(Number(s.weekly_installment))} × {s.total_weeks} wks)
                    </option>
                  ))}
                </select>
                {selectedScheme && (
                  <p className="text-xs text-secondary-500">
                    {ta ? 'ஒப்பந்த திருப்பிச் செலுத்தல்:' : 'Contractual repayment:'}{' '}
                    <strong>{formatCurrency(Number(selectedScheme.weekly_installment) * selectedScheme.total_weeks)}</strong> •{' '}
                    {ta ? 'நோட்டு செலவு:' : 'Note cost:'} {formatCurrency(Number(selectedScheme.note_cost))} •{' '}
                    {ta ? 'நிகர ரொக்கம்:' : 'Net cash/member:'}{' '}
                    <strong>{formatCurrency(Number(selectedScheme.loan_amount) - Number(selectedScheme.note_cost))}</strong>
                  </p>
                )}
                {(defaultPreview?.opening_cash_date || defaultPreview?.max_prior_settlement_date) && (
                  <p className="text-[11px] text-secondary-500 mt-1">
                    {ta ? 'குறைந்தபட்ச வழங்கல் தேதி:' : 'Minimum valid disbursement date:'}{' '}
                    <strong className="font-mono">
                      {[defaultPreview.opening_cash_date, defaultPreview.max_prior_settlement_date]
                        .filter((d): d is string => Boolean(d))
                        .sort()
                        .pop()}
                    </strong>
                  </p>
                )}
              </div>

              {/* Dates & Installment Override */}
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <Input
                  id="renew-start-date"
                  type="date"
                  label={ta ? 'தொடக்க தேதி *' : 'Start Date *'}
                  value={startDate}
                  onChange={(e) => setStartDate(e.target.value)}
                />
                <Input
                  id="renew-disb-date"
                  type="date"
                  label={ta ? 'வழங்கும் தேதி *' : 'Disbursement Date *'}
                  value={disbursementDate}
                  onChange={(e) => setDisbursementDate(e.target.value)}
                />
                <Input
                  id="renew-weekly-inst"
                  type="number"
                  label={ta ? 'வார தவணை (₹)' : 'Weekly Installment (₹)'}
                  value={weeklyInstallment}
                  onChange={(e) => setWeeklyInstallment(e.target.value)}
                />
              </div>

              {/* Funding Source */}
              <div className="flex flex-col gap-1.5">
                <label className="text-sm font-medium text-secondary-900">
                  {ta ? 'நிதி ஆதாரம்' : 'Funding Source'}
                </label>
                <select
                  value={fundingSource}
                  onChange={(e) => {
                    const fs = e.target.value as GroupFundingSource;
                    setFundingSource(fs);
                    if (fs === 'Recycled Collections') setOwnerInvAmount('0');
                  }}
                  className="w-full h-10 px-3 rounded-lg border border-border bg-surface text-sm text-secondary-900"
                >
                  <option value="Recycled Collections">
                    {ta ? 'மறுசுழற்சி வசூல்' : 'Recycled Collections'}
                  </option>
                  <option value="Additional Investment">
                    {ta ? 'கூடுதல் முதலீடு' : 'Additional Investment'}
                  </option>
                </select>
              </div>

              {fundingSource === 'Recycled Collections' && (
                <div className="grid grid-cols-2 gap-2">
                  {(['Fully Recycled', 'Recycled + Owner Investment'] as RecycledSubType[]).map((st) => (
                    <button
                      key={st}
                      type="button"
                      onClick={() => {
                        setRecycledSubType(st);
                        if (st === 'Fully Recycled') setOwnerInvAmount('0');
                      }}
                      className={`p-2.5 rounded-lg border text-xs font-semibold transition-all ${
                        recycledSubType === st
                          ? 'border-primary-600 bg-primary-50 text-primary-900 ring-1 ring-primary-500/30'
                          : 'border-border bg-surface text-secondary-600'
                      }`}
                    >
                      {st === 'Fully Recycled'
                        ? ta ? 'முழு மறுசுழற்சி' : 'Fully Recycled'
                        : ta ? 'மறுசுழற்சி + சொந்த பணம்' : 'Recycled + Owner Cash'}
                    </button>
                  ))}
                </div>
              )}

              {(fundingSource === 'Additional Investment' ||
                (fundingSource === 'Recycled Collections' && recycledSubType === 'Recycled + Owner Investment')) && (
                <Input
                  id="renew-owner-inv"
                  type="number"
                  min="1"
                  step="any"
                  required
                  label={ta ? 'புதிய உரிமையாளர் முதலீடு (₹) *' : 'Genuinely New Owner Investment (₹) *'}
                  helperText={
                    ta
                      ? 'இன்று புதிதாகப் பெறப்பட்ட உரிமையாளர் பணத்தை மட்டும் (> ₹0) உறுதிசெய்து உள்ளிடவும்.'
                      : 'Explicitly enter only genuinely new owner cash received (> ₹0). Zero will be rejected.'
                  }
                  value={ownerInvAmount}
                  onChange={(e) => setOwnerInvAmount(e.target.value)}
                />
              )}

              <Input
                id="renew-remarks"
                label={ta ? 'குறிப்புகள் (விருப்பம்)' : 'Remarks (Optional)'}
                value={remarks}
                onChange={(e) => setRemarks(e.target.value)}
              />
            </div>
          ) : preview ? (
            <div className="space-y-4">
              {/* Blocking Errors / Insufficient Cash Banner */}
              {!preview.is_cash_sufficient && (
                <div className="rounded-xl border border-error-300 bg-error-50 p-3.5 text-xs text-error-800 space-y-1">
                  <div className="font-bold flex items-center gap-1.5">
                    <AlertTriangle className="h-4 w-4 shrink-0" />
                    <span>
                      {ta ? 'போதுமான இருப்பு ரொக்கம் இல்லை' : 'Insufficient Available Cash'}
                    </span>
                  </div>
                  <p>
                    {ta
                      ? `தேவை: ${formatCurrency(Number(preview.total_net_cash_disbursed))} • இருப்பு: ${formatCurrency(Number(preview.effective_available_cash))} • பற்றாக்குறை: ${formatCurrency(Number(preview.cash_shortfall))}`
                      : `Required: ${formatCurrency(Number(preview.total_net_cash_disbursed))} • Available: ${formatCurrency(Number(preview.effective_available_cash))} • Shortfall: ${formatCurrency(Number(preview.cash_shortfall))}`}
                  </p>
                  <p className="text-[11px]">
                    {ta
                      ? 'படி 2-க்கு திரும்பி புதிய உரிமையாளர் முதலீட்டை உள்ளிடவும் அல்லது உறுப்பினர்களைக் குறைக்கவும்.'
                      : 'Go back to Step 2 to record genuinely new owner investment or adjust selected members.'}
                  </p>
                </div>
              )}

              {preview.blocking_errors.length > 0 && preview.is_cash_sufficient && (
                <div className="rounded-xl border border-error-200 bg-error-50 p-3 text-xs text-error-700 space-y-1">
                  {preview.blocking_errors.map((e, idx) => (
                    <div key={idx}>• {e}</div>
                  ))}
                </div>
              )}

              {/* Summary Grid */}
              <div className="grid grid-cols-2 sm:grid-cols-3 gap-2.5 text-xs">
                <div className="rounded-xl border border-border bg-secondary-50/70 p-3">
                  <div className="text-[10px] font-semibold uppercase text-secondary-500">
                    {ta ? 'உறுப்பினர்கள்' : 'Participants'}
                  </div>
                  <div className="text-base font-bold text-secondary-900 mt-0.5">{preview.selected_count}</div>
                  <div className="text-[10px] text-secondary-500">
                    {preview.returning_count} {ta ? 'மீண்டும்' : 'ret.'} • {preview.cross_group_count} {ta ? 'மற்ற குழு' : 'other'} • {preview.new_count} {ta ? 'புதிய' : 'new'}
                  </div>
                </div>
                <div className="rounded-xl border border-border bg-secondary-50/70 p-3">
                  <div className="text-[10px] font-semibold uppercase text-secondary-500">
                    {ta ? 'மொத்த அசல்' : 'Principal'}
                  </div>
                  <div className="text-base font-bold text-secondary-900 mt-0.5">
                    {formatCurrency(Number(preview.total_principal))}
                  </div>
                  <div className="text-[10px] text-secondary-500">
                    {ta ? 'நோட்டு செலவு' : 'Note cost'}: {formatCurrency(Number(preview.total_note_cost))}
                  </div>
                </div>
                <div className="rounded-xl border border-primary-200 bg-primary-50/60 p-3 col-span-2 sm:col-span-1">
                  <div className="text-[10px] font-semibold uppercase text-primary-700">
                    {ta ? 'நிகர ரொக்கம் வழங்கல்' : 'Net Cash Disbursed'}
                  </div>
                  <div className="text-base font-bold text-primary-900 mt-0.5">
                    {formatCurrency(Number(preview.total_net_cash_disbursed))}
                  </div>
                  <div className="text-[10px] text-primary-700">
                    {formatCurrency(Number(preview.net_cash_per_member))} × {preview.selected_count}
                  </div>
                </div>
              </div>

              {/* Repayment & Profit */}
              <div className="rounded-xl border border-border bg-surface p-3.5 text-xs space-y-1.5">
                <div className="flex justify-between">
                  <span className="text-secondary-500">{ta ? 'திட்டம்' : 'Scheme'}</span>
                  <span className="font-semibold text-secondary-900">{preview.scheme_name}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-secondary-500">{ta ? 'வார தவணை × வாரங்கள்' : 'Schedule'}</span>
                  <span className="font-semibold text-secondary-900">
                    {formatCurrency(Number(preview.weekly_installment))} × {preview.scheduled_total_weeks} wks
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-secondary-500">{ta ? 'மொத்த ஒப்பந்த திருப்பிச் செலுத்தல்' : 'Contractual Repayment'}</span>
                  <span className="font-semibold text-secondary-900">
                    {formatCurrency(Number(preview.total_contractual_repayment))}
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-secondary-500">{ta ? 'ஒப்பந்த லாபம்' : 'Agreed Profit'}</span>
                  <span className="font-semibold text-emerald-700">
                    {formatCurrency(Number(preview.total_agreed_profit))}
                  </span>
                </div>
              </div>

              {/* Live Cash Position Box */}
              <div className="rounded-xl border border-border bg-secondary-50/60 p-3.5 text-xs space-y-1.5">
                <div className="font-bold text-secondary-900 flex items-center gap-1.5 mb-1">
                  <Wallet className="h-4 w-4 text-primary-600" />
                  <span>{ta ? 'ரொக்க பாதுகாப்பு சரிபார்ப்பு' : 'Strict Cash Safety Check'}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-secondary-500">{ta ? 'தற்போதைய இருப்பு ரொக்கம்' : 'Current Available Cash'}</span>
                  <span className="font-mono font-semibold text-secondary-900">
                    {formatCurrency(Number(preview.available_cash_before))}
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-secondary-500">{ta ? 'புதிய உரிமையாளர் முதலீடு' : 'New Owner Investment'}</span>
                  <span className="font-mono font-semibold text-emerald-700">
                    +{formatCurrency(Number(preview.effective_new_investment))}
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-secondary-500">{ta ? 'கடன் வழங்கல் (ரொக்கம்)' : 'Net Cash Out'}</span>
                  <span className="font-mono font-semibold text-error-700">
                    -{formatCurrency(Number(preview.total_net_cash_disbursed))}
                  </span>
                </div>
                <div className="flex justify-between pt-1.5 border-t border-border font-bold">
                  <span>{ta ? 'மீதமுள்ள ரொக்கம்' : 'Projected Remaining Cash'}</span>
                  <span
                    className={`font-mono ${
                      Number(preview.projected_remaining_cash) < 0 ? 'text-error-700' : 'text-emerald-700'
                    }`}
                  >
                    {formatCurrency(Number(preview.projected_remaining_cash))}
                  </span>
                </div>
              </div>
            </div>
          ) : null}
        </div>

        {/* Sticky Footer */}
        <div className="shrink-0 border-t border-border bg-surface px-5 py-3 pb-[max(0.75rem,env(safe-area-inset-bottom,0px))] flex items-center justify-between gap-2">
          <div>
            {step > 1 ? (
              <Button
                type="button"
                variant="outline"
                size="sm"
                leftIcon={<ChevronLeft className="h-4 w-4" />}
                disabled={isSubmitting || isLoadingPreview}
                onClick={() => setStep((s) => (s === 3 ? 2 : 1))}
              >
                {ta ? 'பின்னால்' : 'Back'}
              </Button>
            ) : (
              <span className="text-xs font-semibold text-secondary-500">
                {totalSelected} {ta ? 'தேர்வு' : 'selected'}
              </span>
            )}
          </div>

          <div className="flex items-center gap-2">
            <Button type="button" variant="ghost" size="sm" onClick={onClose} disabled={isSubmitting}>
              {ta ? 'ரத்து' : 'Cancel'}
            </Button>
            {step === 1 && (
              <Button
                type="button"
                size="sm"
                className="min-h-[38px] h-auto py-1.5 leading-tight whitespace-normal text-center"
                rightIcon={<ChevronRight className="h-4 w-4 shrink-0" />}
                disabled={
                  totalSelected === 0 ||
                  !defaultPreview?.is_group_eligible ||
                  defaultPreview?.renewal_feature_enabled === false
                }
                onClick={() => {
                  setErrorMsg(null);
                  setStep(2);
                }}
              >
                {ta ? 'அடுத்தது' : 'Next'}
              </Button>
            )}
            {step === 2 && (
              <Button
                type="button"
                size="sm"
                className="min-h-[38px] h-auto py-1.5 leading-tight whitespace-normal text-center"
                isLoading={isLoadingPreview}
                rightIcon={<ChevronRight className="h-4 w-4 shrink-0" />}
                onClick={() => void loadServerPreview()}
              >
                {ta ? 'முன்னோட்டம் பார்' : 'Preview Renewal'}
              </Button>
            )}
            {step === 3 && (
              <Button
                type="button"
                size="sm"
                className="min-h-[40px] h-auto py-2 leading-tight whitespace-normal text-center"
                isLoading={isSubmitting}
                disabled={!preview?.can_confirm}
                leftIcon={<CheckCircle2 className="h-4 w-4 shrink-0" />}
                onClick={() => void handleConfirmRenewal()}
              >
                {ta ? 'உறுதிசெய்து வழங்கு' : 'Confirm & Disburse'}
              </Button>
            )}
          </div>
        </div>
      </div>
    </div>,
    document.body,
  );
}
