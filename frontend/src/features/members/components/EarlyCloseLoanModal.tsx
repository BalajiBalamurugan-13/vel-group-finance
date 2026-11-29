import { useState, useEffect } from 'react';
import { createPortal } from 'react-dom';
import { AlertCircle, CheckCircle2, Loader2, ShieldCheck, X } from 'lucide-react';
import { Button } from '@/components/ui/Button';
import { useLanguage } from '@/i18n';
import { formatCurrency } from '@/utils';
import type { Member } from '../types';
import { useEarlyLoanClosure, useEarlyLoanClosureQuote } from '../hooks/useMembers';
import type { ApiError } from '@/types/common';

interface EarlyCloseLoanModalProps {
  member: Member | null;
  isOpen: boolean;
  onClose: () => void;
  onSuccess?: () => void;
}

export function EarlyCloseLoanModal({
  member,
  isOpen,
  onClose,
  onSuccess,
}: EarlyCloseLoanModalProps) {
  const { language } = useLanguage();
  const todayStr = new Date().toISOString().split('T')[0];

  const [settlementDate, setSettlementDate] = useState<string>(todayStr);
  const [remarks, setRemarks] = useState<string>('');
  const [apiError, setApiError] = useState<string | null>(null);
  const [successInfo, setSuccessInfo] = useState<{
    receiptCode?: string | null;
    amount: number;
  } | null>(null);

  // Fetch authoritative quote from backend
  const {
    data: quote,
    isLoading: isLoadingQuote,
    isError: isQuoteError,
    error: quoteErrorObj,
  } = useEarlyLoanClosureQuote(member?.id, isOpen);

  const { mutateAsync: closeLoanEarly, isPending: isSubmitting } = useEarlyLoanClosure();

  // Reset local state when modal opens
  useEffect(() => {
    if (isOpen) {
      setSettlementDate(todayStr);
      setRemarks('');
      setApiError(null);
      setSuccessInfo(null);
    }
  }, [isOpen, todayStr]);

  // Lock body scroll
  useEffect(() => {
    if (isOpen) {
      const originalOverflow = document.body.style.overflow;
      document.body.style.overflow = 'hidden';
      return () => {
        document.body.style.overflow = originalOverflow;
      };
    }
  }, [isOpen]);

  // ESC key to close
  useEffect(() => {
    if (!isOpen) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !isSubmitting) {
        onClose();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isOpen, isSubmitting, onClose]);

  if (!isOpen || !member) return null;

  const handleConfirm = async () => {
    setApiError(null);
    try {
      const result = await closeLoanEarly({
        id: member.id,
        payload: {
          settlement_date: settlementDate || todayStr,
          remarks: remarks.trim() || undefined,
        },
      });

      setSuccessInfo({
        receiptCode: result.receipt_code,
        amount: Number(result.early_closure_amount || quote?.early_closure_amount || 0),
      });

      if (onSuccess) {
        onSuccess();
      }
    } catch (err: unknown) {
      const apiErr = err as ApiError;
      setApiError(
        apiErr.message ||
          (language === 'ta'
            ? 'முன்கூட்டியே கடன் முடித்தல் தோல்வியடைந்தது. மீண்டும் முயற்சிக்கவும்.'
            : 'Failed to record early loan closure. Please try again.')
      );
    }
  };

  const isEligible = quote?.is_eligible ?? false;

  return createPortal(
    <div
      className="fixed inset-0 z-modal flex items-center justify-center p-4 bg-secondary-900/60 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      onClick={(e) => {
        if (e.target === e.currentTarget && !isSubmitting) {
          onClose();
        }
      }}
    >
      <div
        className="w-full max-w-lg rounded-2xl bg-surface shadow-2xl border border-border animate-in fade-in zoom-in-95 duration-150 overflow-hidden flex flex-col max-h-[90vh]"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="flex items-center justify-between border-b border-border px-5 py-4 bg-surface">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-primary-100/80 text-primary-700">
              <ShieldCheck className="h-5 w-5" />
            </div>
            <div>
              <h3 className="text-base font-bold text-secondary-900">
                {language === 'ta' ? 'முன்கூட்டியே கடன் முடித்தல்' : 'Early Close Loan'}
              </h3>
              <p className="text-xs text-secondary-500">
                {member.member_name} {member.member_code ? `(${member.member_code})` : ''}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={isSubmitting}
            className="rounded-lg p-1.5 text-secondary-400 hover:bg-secondary-100 hover:text-secondary-600 transition-colors disabled:opacity-50"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        {/* Content Body */}
        <div className="p-5 space-y-4 overflow-y-auto">
          {/* Success View */}
          {successInfo ? (
            <div className="rounded-xl border border-success-200 bg-success-50/70 p-5 text-center space-y-3">
              <div className="inline-flex h-12 w-12 items-center justify-center rounded-full bg-success-100 text-success-600 mx-auto">
                <CheckCircle2 className="h-6 w-6" />
              </div>
              <div>
                <h4 className="text-base font-bold text-success-900">
                  {language === 'ta' ? 'கடன் வெற்றிகரமாக முடிக்கப்பட்டது!' : 'Loan Closed Successfully!'}
                </h4>
                <p className="text-xs text-success-700 mt-1">
                  {language === 'ta'
                    ? `${formatCurrency(successInfo.amount)} வசூல் செய்யப்பட்டது. ரசீது எண்: ${successInfo.receiptCode || 'RCP'}`
                    : `Settlement of ${formatCurrency(successInfo.amount)} recorded. Receipt: ${successInfo.receiptCode || 'RCP'}`}
                </p>
              </div>
              <div className="text-xs text-secondary-600 bg-surface rounded-lg p-3 border border-success-200 text-left space-y-1">
                <p className="font-semibold text-secondary-900">
                  ✓ {language === 'ta' ? '18/18 தவணைகளும் முடிந்தது (100% பூர்த்தி)' : '18/18 Installments Complete (100%)'}
                </p>
                <p className="text-secondary-500">
                  ✓ {language === 'ta' ? 'இந்த உறுப்பினர் இனி வாராந்திர வசூல் பட்டியல்களில் தோன்ற மாட்டார்' : 'Member excluded from future weekly collection workflows'}
                </p>
                <p className="text-secondary-500">
                  ✓ {language === 'ta' ? 'குழுவின் மற்ற உறுப்பினர்கள் வழக்கம் போல் தொடர்வார்கள்' : 'Other group members continue on normal schedule'}
                </p>
              </div>
              <Button
                variant="primary"
                onClick={onClose}
                className="w-full mt-2"
              >
                {language === 'ta' ? 'சரி' : 'Done'}
              </Button>
            </div>
          ) : isLoadingQuote ? (
            <div className="py-12 text-center space-y-3">
              <Loader2 className="h-8 w-8 animate-spin text-primary-600 mx-auto" />
              <p className="text-sm text-secondary-500">
                {language === 'ta' ? 'கணக்கீடுகள் ஏற்றப்படுகின்றன...' : 'Calculating early closure settlement...'}
              </p>
            </div>
          ) : isQuoteError || !quote ? (
            <div className="rounded-xl border border-error-200 bg-error-50 p-4 flex items-start gap-3">
              <AlertCircle className="h-5 w-5 text-error-600 flex-shrink-0 mt-0.5" />
              <div className="text-xs text-error-800">
                <p className="font-semibold">
                  {language === 'ta' ? 'கணக்கீடு பிழை' : 'Calculation Error'}
                </p>
                <p className="mt-1">
                  {(quoteErrorObj as any)?.message ||
                    (language === 'ta'
                      ? 'கடன் விவரங்களை மீட்டெடுக்க முடியவில்லை.'
                      : 'Unable to calculate settlement quote.')}
                </p>
              </div>
            </div>
          ) : (
            <>
              {/* Ineligibility Warning Banner if ineligible */}
              {!isEligible && (
                <div className="rounded-xl border border-warning-200 bg-warning-50 p-3.5 flex items-start gap-3">
                  <AlertCircle className="h-5 w-5 text-warning-600 flex-shrink-0 mt-0.5" />
                  <div className="text-xs text-warning-900">
                    <p className="font-semibold">
                      {language === 'ta' ? 'தகுதி இல்லை' : 'Not Eligible for Early Closure'}
                    </p>
                    <p className="mt-0.5 text-warning-700">
                      {quote.ineligibility_reason ||
                        (language === 'ta'
                          ? 'இந்தக் கடன் ஏற்கனவே முடிக்கப்பட்டுள்ளது அல்லது முழுமையாக செலுத்தப்பட்டுள்ளது.'
                          : 'This loan is already completed or fully settled.')}
                    </p>
                  </div>
                </div>
              )}

              {/* Loan Context Overview */}
              <div className="rounded-xl border border-border bg-secondary-50/50 p-3.5 space-y-2 text-xs">
                <div className="flex items-center justify-between text-secondary-600">
                  <span>{language === 'ta' ? 'குழு மற்றும் சுழற்சி' : 'Group & Cycle'}:</span>
                  <span className="font-semibold text-secondary-900">
                    {quote.group_name} · {language === 'ta' ? `சுழற்சி ${quote.cycle_number}` : `Cycle ${quote.cycle_number}`}
                  </span>
                </div>
                <div className="flex items-center justify-between text-secondary-600">
                  <span>{language === 'ta' ? 'கடன் திட்டம்' : 'Loan Scheme'}:</span>
                  <span className="font-semibold text-secondary-900">
                    {quote.scheme_name} ({formatCurrency(quote.loan_amount)})
                  </span>
                </div>
                <div className="flex items-center justify-between text-secondary-600">
                  <span>{language === 'ta' ? 'வாராந்திர தவணை' : 'Weekly Installment'}:</span>
                  <span className="font-semibold text-secondary-900">
                    {formatCurrency(quote.weekly_installment)} / {language === 'ta' ? 'வாரம்' : 'week'}
                  </span>
                </div>
              </div>

              {/* Installment Breakdown Grid */}
              <div className="grid grid-cols-3 gap-2 text-center">
                <div className="rounded-xl border border-border p-2.5 bg-surface">
                  <span className="text-[11px] font-medium text-secondary-500 block uppercase">
                    {language === 'ta' ? 'மொத்த வாரங்கள்' : 'Total Weeks'}
                  </span>
                  <span className="text-base font-bold text-secondary-900 mt-0.5 block">
                    {quote.total_weeks}
                  </span>
                </div>
                <div className="rounded-xl border border-border p-2.5 bg-surface">
                  <span className="text-[11px] font-medium text-secondary-500 block uppercase">
                    {language === 'ta' ? 'செலுத்தியவை' : 'Paid Weeks'}
                  </span>
                  <span className="text-base font-bold text-primary-700 mt-0.5 block">
                    {quote.weeks_paid}
                  </span>
                </div>
                <div className="rounded-xl border border-border p-2.5 bg-surface">
                  <span className="text-[11px] font-medium text-secondary-500 block uppercase">
                    {language === 'ta' ? 'மீதமுள்ளவை' : 'Remaining'}
                  </span>
                  <span className="text-base font-bold text-warning-600 mt-0.5 block">
                    {quote.remaining_weeks} {language === 'ta' ? 'தவணைகள்' : 'weeks'}
                  </span>
                </div>
              </div>

              {/* Settlement Amount Banner */}
              <div className="rounded-xl border border-emerald-300 bg-emerald-50/70 p-4 text-center">
                <span className="text-xs font-semibold uppercase tracking-wider text-emerald-800 block">
                  {language === 'ta' ? 'முன்கூட்டியே முடிக்கும் மொத்தத் தொகை' : 'Total Early Closure Settlement Amount'}
                </span>
                <span className="text-2xl font-extrabold text-emerald-700 mt-1 block">
                  {formatCurrency(quote.early_closure_amount)}
                </span>
                <span className="text-[11px] text-emerald-600 mt-1 block">
                  {language === 'ta'
                    ? `${quote.remaining_weeks} தவணைகள் × ${formatCurrency(quote.weekly_installment)} (100% முழுத் தொகை)`
                    : `${quote.remaining_weeks} remaining installments × ${formatCurrency(quote.weekly_installment)} (100% full settlement)`}
                </span>
              </div>

              {/* Collection Date Picker */}
              <div className="space-y-1.5">
                <label className="block text-xs font-semibold text-secondary-700">
                  {language === 'ta' ? 'வசூல் செய்யப்பட்ட தேதி' : 'Actual Collection Date'}{' '}
                  <span className="text-error-500">*</span>
                </label>
                <input
                  type="date"
                  max={todayStr}
                  value={settlementDate}
                  onChange={(e) => setSettlementDate(e.target.value)}
                  disabled={!isEligible || isSubmitting}
                  className="w-full h-10 px-3 bg-surface border border-border rounded-lg text-sm text-secondary-900 focus:outline-none focus:ring-2 focus:ring-primary-500 disabled:bg-secondary-50 disabled:cursor-not-allowed font-sans"
                />
                <p className="text-[11px] text-secondary-400">
                  {language === 'ta'
                    ? 'பணம் பெற்ற உண்மையான தேதி. எதிர்கால தேதிகள் அனுமதிக்கப்படாது.'
                    : 'Actual date cash was received. Future dates are prohibited.'}
                </p>
              </div>

              {/* Optional Remarks */}
              <div className="space-y-1.5">
                <label className="block text-xs font-semibold text-secondary-700">
                  {language === 'ta' ? 'குறிப்புகள் (விருப்பத்தேர்வு)' : 'Remarks (Optional)'}
                </label>
                <input
                  type="text"
                  placeholder={
                    language === 'ta'
                      ? 'முன்கூட்டியே கடன் முடித்தல்'
                      : 'Early loan closure settlement'
                  }
                  value={remarks}
                  onChange={(e) => setRemarks(e.target.value)}
                  disabled={!isEligible || isSubmitting}
                  className="w-full h-10 px-3 bg-surface border border-border rounded-lg text-sm text-secondary-900 focus:outline-none focus:ring-2 focus:ring-primary-500 disabled:bg-secondary-50 disabled:cursor-not-allowed font-sans"
                />
              </div>

              {/* API Error Banner */}
              {apiError && (
                <div className="rounded-xl border border-error-200 bg-error-50 p-3 text-xs text-error-700 flex items-center gap-2">
                  <AlertCircle className="h-4 w-4 shrink-0 text-error-600" />
                  <span>{apiError}</span>
                </div>
              )}
            </>
          )}
        </div>

        {/* Modal Footer */}
        {!successInfo && (
          <div className="flex items-center justify-between border-t border-border px-5 py-3.5 bg-surface">
            <Button
              variant="outline"
              onClick={onClose}
              disabled={isSubmitting}
            >
              {language === 'ta' ? 'ரத்துசெய்' : 'Cancel'}
            </Button>
            <Button
              variant="primary"
              disabled={!isEligible || isSubmitting || isLoadingQuote || !quote}
              onClick={handleConfirm}
              className="bg-emerald-600 hover:bg-emerald-700 text-white min-w-[140px]"
            >
              {isSubmitting ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin mr-2" />
                  {language === 'ta' ? 'பதிவாகிறது...' : 'Settling...'}
                </>
              ) : (
                <>
                  <CheckCircle2 className="h-4 w-4 mr-1.5" />
                  {language === 'ta'
                    ? `முடி & உறுதிசெய் (${formatCurrency(quote?.early_closure_amount || 0)})`
                    : `Confirm & Settle (${formatCurrency(quote?.early_closure_amount || 0)})`}
                </>
              )}
            </Button>
          </div>
        )}
      </div>
    </div>,
    document.body
  );
}
