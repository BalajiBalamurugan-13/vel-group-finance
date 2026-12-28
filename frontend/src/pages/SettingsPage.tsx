/**
 * VEL Finance — Account & Settings Page (Cobalt)
 * ─────────────────────────────────────────────────────────────────────────────
 * Uses real Auth context, Language context, and existing routes.
 * Zero extra network requests or placeholder features.
 */
import { useNavigate } from 'react-router-dom';
import { ChevronRight, FileBadge, Globe, Lock, LogOut, MapPin } from 'lucide-react';
import { PageContainer } from '@/components/common/PageContainer';
import { LanguageToggle } from '@/components/common/LanguageToggle';
import { Card } from '@/components/ui/Card';
import { useDocumentTitle } from '@/hooks';
import { useAuth } from '@/features/auth';
import { useLanguage } from '@/i18n';
import { ROUTES } from '@/constants';

export function SettingsPage() {
  const { t, language } = useLanguage();
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  const isTa = language === 'ta';
  useDocumentTitle(`${t('nav.settings')} | VEL Finance`);

  const initials = (user?.email?.slice(0, 2) || 'VF').toUpperCase();

  return (
    <PageContainer className="max-w-[1040px]">
      <div className="mb-4 sm:mb-5">
        <h1 className="text-[22px] sm:text-[26px] font-semibold tracking-tight text-secondary-900">
          {t('nav.settings')}
        </h1>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-4 items-start">
        {/* Account & Preferences */}
        <Card className="p-4 sm:p-5 space-y-4">
          <h2 className="text-[15px] font-semibold text-secondary-900">
            {isTa ? 'தனியார் குடும்பக் கணக்கு' : 'Private family account'}
          </h2>

          <div className="flex items-center gap-3 pb-4 border-b border-border">
            <span className="h-10 w-10 rounded-full bg-primary-700 text-white text-sm font-semibold flex items-center justify-center flex-shrink-0">
              {initials}
            </span>
            <div className="min-w-0">
              <p className="text-sm font-semibold text-secondary-900 truncate">
                {isTa ? 'VEL குடும்பப் பணியிடம்' : 'VEL family workspace'}
              </p>
              <p className="text-xs text-secondary-500 truncate">{user?.email || '—'}</p>
            </div>
          </div>

          <div className="flex items-center justify-between gap-3 py-1">
            <div className="flex items-center gap-3 min-w-0">
              <span className="h-9 w-9 rounded-[9px] bg-primary-50 border border-border flex items-center justify-center text-primary-700 flex-shrink-0">
                <Globe className="h-4 w-4" aria-hidden="true" />
              </span>
              <span className="text-sm font-medium text-secondary-900">
                {isTa ? 'மொழி' : 'Language'}
              </span>
            </div>
            <LanguageToggle showIcon={false} />
          </div>

          <div className="flex items-center gap-3 py-2 border-t border-border text-xs text-secondary-500">
            <Lock className="h-4 w-4 text-primary-700 flex-shrink-0" aria-hidden="true" />
            <span>
              {isTa
                ? 'அங்கீகரிக்கப்பட்ட குடும்பக் கணக்குகளுக்கு மட்டுமே அணுகல்.'
                : 'Restricted to approved family accounts only.'}
            </span>
          </div>

          <button
            type="button"
            onClick={() => void logout()}
            className="w-full min-h-[44px] rounded-[10px] border border-error-100 bg-error-50 hover:bg-error-100 text-error-700 text-sm font-semibold flex items-center justify-center gap-2 transition-colors"
          >
            <LogOut className="h-4 w-4" aria-hidden="true" />
            <span>{isTa ? 'வெளியேறு' : 'Sign Out'}</span>
          </button>
        </Card>

        {/* Business Setup Shortcuts */}
        <Card className="p-4 sm:p-5 space-y-2.5">
          <h2 className="text-[15px] font-semibold text-secondary-900 mb-1">
            {isTa ? 'வணிக அமைப்பு' : 'Business setup'}
          </h2>

          <button
            type="button"
            onClick={() => navigate(ROUTES.PLACES)}
            className="w-full flex items-center gap-3 px-3.5 py-3 min-h-[58px] rounded-[12px] border border-border hover:bg-secondary-50 text-left transition-colors"
          >
            <span className="h-9 w-9 rounded-[9px] bg-primary-50 border border-border flex items-center justify-center text-primary-700 flex-shrink-0">
              <MapPin className="h-4 w-4" aria-hidden="true" />
            </span>
            <span className="text-sm font-semibold text-secondary-900 flex-1 truncate">
              {t('nav.places')}
            </span>
            <ChevronRight className="h-4 w-4 text-primary-700 flex-shrink-0" aria-hidden="true" />
          </button>

          <button
            type="button"
            onClick={() => navigate(ROUTES.SCHEMES)}
            className="w-full flex items-center gap-3 px-3.5 py-3 min-h-[58px] rounded-[12px] border border-border hover:bg-secondary-50 text-left transition-colors"
          >
            <span className="h-9 w-9 rounded-[9px] bg-primary-50 border border-border flex items-center justify-center text-primary-700 flex-shrink-0">
              <FileBadge className="h-4 w-4" aria-hidden="true" />
            </span>
            <span className="text-sm font-semibold text-secondary-900 flex-1 truncate">
              {t('nav.schemes')}
            </span>
            <ChevronRight className="h-4 w-4 text-primary-700 flex-shrink-0" aria-hidden="true" />
          </button>
        </Card>
      </div>
    </PageContainer>
  );
}
