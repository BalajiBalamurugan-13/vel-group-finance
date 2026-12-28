/**
 * VEL Finance — Desktop Header Component (Cobalt)
 * ─────────────────────────────────────────────────────────────────────────────
 * Clean white topbar: dynamic route breadcrumb, EN/தமிழ் switch, and account menu.
 */
import { useEffect, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { LogOut, Settings, User } from 'lucide-react';
import { LanguageToggle } from '@/components/common/LanguageToggle';
import { ROUTES } from '@/constants';
import { useAuth } from '@/features/auth';
import { useLanguage } from '@/i18n';

export function Header() {
  const { user, logout } = useAuth();
  const { t, language } = useLanguage();
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const isTa = language === 'ta';
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const onDocClick = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setMenuOpen(false);
      }
    };
    document.addEventListener('mousedown', onDocClick);
    return () => document.removeEventListener('mousedown', onDocClick);
  }, []);

  const routeLabelMap: Record<string, string> = {
    [ROUTES.DASHBOARD]: t('nav.dashboard'),
    [ROUTES.COLLECTIONS]: t('nav.collections'),
    [ROUTES.GROUPS]: t('nav.groups'),
    [ROUTES.MEMBERS]: t('nav.members'),
    [ROUTES.COLLECTION_SHEET]: t('nav.collectionSheet'),
    [ROUTES.PLACES]: t('nav.places'),
    [ROUTES.PROFIT]: t('nav.profit'),
    [ROUTES.LOAN_RISK]: t('nav.loanRisk'),
    [ROUTES.SCHEMES]: t('nav.schemes'),
    [ROUTES.SETTINGS]: t('nav.settings'),
  };

  const currentLabel = routeLabelMap[pathname] || t('nav.dashboard');
  const initials = (user?.email?.slice(0, 2) || 'VF').toUpperCase();

  return (
    <header
      className="h-16 flex-shrink-0 flex items-center justify-between px-8 bg-surface border-b border-border"
      role="banner"
    >
      {/* Breadcrumb */}
      <div className="text-[13px] font-medium text-secondary-500 truncate">
        <span>{isTa ? 'பணியிடம்' : 'Workspace'}</span>
        <span className="mx-2 text-secondary-300">/</span>
        <strong className="font-semibold text-secondary-900">{currentLabel}</strong>
      </div>

      {/* Right Actions */}
      <div className="flex items-center gap-3 ml-4 flex-shrink-0">
        <LanguageToggle showIcon={false} />

        <div className="relative" ref={menuRef}>
          <button
            type="button"
            onClick={() => setMenuOpen((prev) => !prev)}
            className="flex items-center justify-center w-9 h-9 rounded-full bg-primary-700 text-white hover:bg-primary-800 font-semibold text-xs min-h-[44px] min-w-[44px] transition-colors"
            aria-label={isTa ? 'பயனர் மெனு' : 'Account menu'}
            aria-expanded={menuOpen}
            title={user?.email || 'Account'}
          >
            {initials}
          </button>

          {menuOpen && (
            <div
              role="menu"
              className="absolute right-0 mt-2 w-60 rounded-xl bg-surface border border-border shadow-lg p-2 z-50"
            >
              <div className="px-3 py-2 border-b border-border flex items-center gap-2">
                <User className="h-4 w-4 text-primary-600 flex-shrink-0" />
                <div className="min-w-0">
                  <p className="text-[11px] font-semibold text-secondary-900">
                    {isTa ? 'குடும்பக் கணக்கு' : 'Family account'}
                  </p>
                  <p className="text-[11px] text-secondary-500 truncate">{user?.email}</p>
                </div>
              </div>
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  setMenuOpen(false);
                  navigate(ROUTES.SETTINGS);
                }}
                className="w-full mt-1 flex items-center gap-2 px-3 py-2 rounded-lg text-xs font-medium text-secondary-700 hover:bg-secondary-50 transition-colors"
              >
                <Settings className="h-4 w-4 text-secondary-500" />
                <span>{t('nav.settings')}</span>
              </button>
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  setMenuOpen(false);
                  void logout();
                }}
                className="w-full mt-0.5 flex items-center gap-2 px-3 py-2 rounded-lg text-xs font-semibold text-error-700 hover:bg-error-50 transition-colors"
              >
                <LogOut className="h-4 w-4" />
                <span>{isTa ? 'வெளியேறு' : 'Sign Out'}</span>
              </button>
            </div>
          )}
        </div>
      </div>
    </header>
  );
}
