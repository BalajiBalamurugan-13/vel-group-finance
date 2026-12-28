import { useState, type FormEvent } from 'react';
import { Eye, EyeOff, Lock, AlertCircle, Loader2 } from 'lucide-react';
import velLogo from '@/assets/Vel finance logo white.png';
import { LanguageToggle } from '@/components/common/LanguageToggle';
import { useLanguage } from '@/i18n';
import { useAuth } from './AuthContext';

export function LoginPage() {
  const { language } = useLanguage();
  const isTa = language === 'ta';
  const { login, authNotice, clearAuthNotice } = useAuth();

  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!email.trim() || !password) {
      setErrorMsg(
        isTa
          ? 'மின்னஞ்சல் மற்றும் கடவுச்சொல்லை உள்ளிடவும்.'
          : 'Please enter both email and password.',
      );
      return;
    }

    try {
      setSubmitting(true);
      setErrorMsg(null);
      clearAuthNotice();
      await login(email, password);
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Sign in failed.';
      setErrorMsg(msg);
    } finally {
      setSubmitting(false);
    }
  };

  const activeError = errorMsg || authNotice;

  return (
    <div className="min-h-[100dvh] bg-background flex flex-col">
      {/* Top strip with safe-area padding */}
      <div
        className="flex justify-end px-4 py-3"
        style={{ paddingTop: 'max(12px, env(safe-area-inset-top, 0px))' }}
      >
        <LanguageToggle showIcon={false} />
      </div>

      <div className="flex-1 flex items-center justify-center px-4 pb-10">
        <div className="w-full max-w-[380px] bg-surface border border-border rounded-[20px] shadow-[var(--shadow-lg)] overflow-hidden">
          {/* Deep Navy Brand Header */}
          <div className="bg-[#111C43] px-6 py-6 flex flex-col items-center text-center gap-2.5">
            <img src={velLogo} alt="VEL Finance" className="h-14 w-14 object-contain" />
            <div>
              <h1 className="text-[19px] font-bold text-white tracking-tight">
                {isTa ? 'VEL நிதி' : 'VEL Group Finance'}
              </h1>
              <p className="text-[11px] font-medium text-[#C7D4F4] mt-0.5 inline-flex items-center gap-1.5">
                <Lock className="h-3 w-3 text-[#5B80FF]" aria-hidden="true" />
                {isTa ? 'தனியார் குடும்ப அணுகல்' : 'Private family access'}
              </p>
            </div>
          </div>

          <div className="p-6 space-y-4">
            {activeError && (
              <div
                role="alert"
                className="flex items-start gap-2 rounded-[10px] bg-error-50 border border-error-100 px-3 py-2.5 text-xs text-error-700"
              >
                <AlertCircle className="h-4 w-4 text-error-600 flex-shrink-0 mt-0.5" />
                <span>{activeError}</span>
              </div>
            )}

            <form onSubmit={handleSubmit} className="space-y-4">
              <div>
                <label
                  htmlFor="login-email"
                  className="block text-xs font-semibold text-secondary-700 mb-1.5"
                >
                  {isTa ? 'மின்னஞ்சல்' : 'Email'}
                </label>
                <input
                  id="login-email"
                  type="email"
                  autoComplete="email"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="name@example.com"
                  disabled={submitting}
                  className="w-full h-11 min-h-[44px] px-3.5 rounded-[10px] bg-surface border border-border text-sm text-secondary-900 placeholder:text-secondary-400 focus:outline-none focus:border-primary-600 focus:ring-2 focus:ring-primary-500/20 disabled:opacity-60"
                />
              </div>

              <div>
                <label
                  htmlFor="login-password"
                  className="block text-xs font-semibold text-secondary-700 mb-1.5"
                >
                  {isTa ? 'கடவுச்சொல்' : 'Password'}
                </label>
                <div className="relative">
                  <input
                    id="login-password"
                    type={showPassword ? 'text' : 'password'}
                    autoComplete="current-password"
                    required
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    placeholder="••••••••"
                    disabled={submitting}
                    className="w-full h-11 min-h-[44px] pl-3.5 pr-11 rounded-[10px] bg-surface border border-border text-sm text-secondary-900 placeholder:text-secondary-400 focus:outline-none focus:border-primary-600 focus:ring-2 focus:ring-primary-500/20 disabled:opacity-60"
                  />
                  <button
                    type="button"
                    onClick={() => setShowPassword((prev) => !prev)}
                    className="absolute right-0 top-0 h-11 w-11 flex items-center justify-center text-secondary-400 hover:text-secondary-700"
                    aria-label={showPassword ? 'Hide password' : 'Show password'}
                  >
                    {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                  </button>
                </div>
              </div>

              <button
                type="submit"
                disabled={submitting}
                className="w-full h-11 min-h-[46px] rounded-[10px] bg-primary-600 hover:bg-primary-700 active:bg-primary-800 text-white text-sm font-semibold flex items-center justify-center gap-2 transition-colors disabled:opacity-60"
              >
                {submitting ? (
                  <>
                    <Loader2 className="h-4 w-4 animate-spin" />
                    {isTa ? 'உள்நுழைகிறது…' : 'Signing in…'}
                  </>
                ) : isTa ? (
                  'உள்நுழைக'
                ) : (
                  'Sign In'
                )}
              </button>
            </form>

            <p className="text-[11px] text-center text-secondary-500">
              {isTa
                ? 'பொதுப் பதிவு இல்லை.'
                : 'No public sign-up. Approved accounts only.'}
            </p>
          </div>
        </div>
      </div>
    </div>
  );
}
