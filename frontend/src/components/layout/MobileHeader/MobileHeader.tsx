/**
 * VEL Finance — Mobile Header & Left Hamburger Drawer (Cobalt)
 * ─────────────────────────────────────────────────────────────────────────────
 * Compact top header with left hamburger button, original gold VEL brand logo,
 * and EN/தமிழ் toggle. Drawer contains every existing page with grouped navigation,
 * safe-area insets, and comfortable 44px+ touch targets.
 */
import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { NavLink } from 'react-router-dom';
import {
  Menu,
  X,
  LayoutDashboard,
  ReceiptText,
  Users,
  UserCheck,
  Printer,
  MapPin,
  TrendingUp,
  ShieldAlert,
  FileBadge,
  Settings,
  LogOut,
} from 'lucide-react';
import velLogo from '@/assets/Vel finance logo white.png';
import { LanguageToggle } from '@/components/common/LanguageToggle';
import { ROUTES } from '@/constants';
import { cn } from '@/lib/cn';
import { useAuth } from '@/features/auth';
import { useLanguage } from '@/i18n';

export function MobileHeader() {
  const { user, logout } = useAuth();
  const { t, language } = useLanguage();
  const isTa = language === 'ta';
  const [drawerOpen, setDrawerOpen] = useState(false);

  useEffect(() => {
    if (!drawerOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setDrawerOpen(false);
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [drawerOpen]);

  const sections = [
    {
      title: isTa ? 'தினசரி வேலை' : 'Daily operations',
      items: [
        { label: t('nav.dashboard'), path: ROUTES.DASHBOARD, icon: LayoutDashboard },
        { label: t('nav.collections'), path: ROUTES.COLLECTIONS, icon: ReceiptText },
        { label: t('nav.groups'), path: ROUTES.GROUPS, icon: Users },
        { label: t('nav.members'), path: ROUTES.MEMBERS, icon: UserCheck },
        { label: t('nav.collectionSheet'), path: ROUTES.COLLECTION_SHEET, icon: Printer },
        { label: t('nav.places'), path: ROUTES.PLACES, icon: MapPin },
      ],
    },
    {
      title: isTa ? 'வணிக விவரம்' : 'Business insights',
      items: [
        { label: t('nav.profit'), path: ROUTES.PROFIT, icon: TrendingUp },
        { label: t('nav.loanRisk'), path: ROUTES.LOAN_RISK, icon: ShieldAlert },
      ],
    },
    {
      title: isTa ? 'நிர்வாகம்' : 'Administration',
      items: [
        { label: t('nav.schemes'), path: ROUTES.SCHEMES, icon: FileBadge },
        { label: t('nav.settings'), path: ROUTES.SETTINGS, icon: Settings },
      ],
    },
  ];

  const initials = (user?.email?.slice(0, 2) || 'VF').toUpperCase();

  return (
    <>
      <header
        className="fixed top-0 left-0 right-0 z-sticky flex items-center gap-2 px-3 bg-surface border-b border-border"
        style={{
          height: 'calc(58px + env(safe-area-inset-top, 0px))',
          paddingTop: 'env(safe-area-inset-top, 0px)',
        }}
        role="banner"
      >
        <button
          type="button"
          onClick={() => setDrawerOpen(true)}
          aria-label={isTa ? 'மெனுவை திற' : 'Open menu'}
          aria-expanded={drawerOpen}
          className="h-11 w-11 min-h-[44px] min-w-[44px] -ml-1 rounded-lg flex items-center justify-center text-secondary-900 hover:bg-secondary-50 active:bg-secondary-100 transition-colors flex-shrink-0"
        >
          <Menu className="h-[22px] w-[22px]" aria-hidden="true" />
        </button>

        <NavLink
          to={ROUTES.DASHBOARD}
          className="flex items-center gap-2 min-w-0 flex-1 no-underline"
        >
          <img
            src={velLogo}
            alt="VEL Finance"
            className="h-8 w-8 object-contain flex-shrink-0"
          />
          <div className="leading-tight min-w-0">
            <span className="font-bold text-secondary-900 text-[14px] sm:text-[15px] tracking-tight block truncate">
              VEL Finance
            </span>
            <span className="hidden min-[340px]:block text-[9px] font-semibold tracking-[0.08em] uppercase text-primary-700 truncate">
              Group Finance
            </span>
          </div>
        </NavLink>

        <div className="flex-shrink-0">
          <LanguageToggle showIcon={false} />
        </div>
      </header>

      {drawerOpen &&
        createPortal(
          <div
            className="fixed inset-0 z-modal flex bg-[#0a142d]/60 backdrop-blur-[1px]"
            role="dialog"
            aria-modal="true"
            aria-label={isTa ? 'வழிசெலுத்தல் மெனு' : 'Navigation menu'}
            onClick={(e) => {
              if (e.target === e.currentTarget) setDrawerOpen(false);
            }}
          >
            <aside
              className="w-[290px] max-w-[86vw] h-full bg-[#111C43] text-[#C7D4F4] flex flex-col shadow-2xl overflow-hidden"
              style={{
                paddingTop: 'max(14px, env(safe-area-inset-top, 0px))',
                paddingBottom: 'max(14px, env(safe-area-inset-bottom, 0px))',
              }}
            >
              {/* Drawer Brand Header */}
              <div className="flex items-center gap-2.5 px-4 pb-4 border-b border-white/10">
                <img
                  src={velLogo}
                  alt="VEL Finance"
                  className="h-10 w-10 object-contain flex-shrink-0"
                />
                <div className="min-w-0 flex-1 leading-tight">
                  <p className="text-[16px] font-bold text-white tracking-tight">VEL Finance</p>
                  <p className="text-[10px] font-semibold tracking-[0.14em] uppercase text-[#C7D4F4]/75">
                    Group Finance
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => setDrawerOpen(false)}
                  aria-label={isTa ? 'மெனுவை மூடு' : 'Close menu'}
                  className="h-11 w-11 min-h-[44px] min-w-[44px] rounded-lg flex items-center justify-center text-[#C7D4F4] hover:bg-white/10 hover:text-white transition-colors flex-shrink-0"
                >
                  <X className="h-5 w-5" />
                </button>
              </div>

              {/* All Navigation Pages */}
              <nav className="flex-1 overflow-y-auto px-3 py-3 space-y-4">
                {sections.map((section) => (
                  <div key={section.title}>
                    <p className="px-3 pb-1.5 text-[10px] font-bold uppercase tracking-[0.12em] text-[#C7D4F4]/55">
                      {section.title}
                    </p>
                    <div className="space-y-0.5">
                      {section.items.map((item) => {
                        const Icon = item.icon;
                        return (
                          <NavLink
                            key={item.path}
                            to={item.path}
                            onClick={() => setDrawerOpen(false)}
                            className={({ isActive }) =>
                              cn(
                                'relative flex items-center gap-3 px-3 rounded-lg text-[14px] min-h-[46px] transition-colors',
                                isActive
                                  ? 'bg-[#203E84] text-white font-semibold'
                                  : 'text-[#C7D4F4] font-medium hover:bg-white/10 hover:text-white',
                              )
                            }
                          >
                            {({ isActive }) => (
                              <>
                                {isActive && (
                                  <span
                                    className="absolute left-0 top-2 bottom-2 w-[3px] rounded-r bg-[#5B80FF]"
                                    aria-hidden="true"
                                  />
                                )}
                                <Icon
                                  className={cn(
                                    'w-[19px] h-[19px] flex-shrink-0',
                                    isActive ? 'text-[#5B80FF]' : 'text-[#C7D4F4]/85',
                                  )}
                                  aria-hidden="true"
                                />
                                <span className="truncate">{item.label}</span>
                              </>
                            )}
                          </NavLink>
                        );
                      })}
                    </div>
                  </div>
                ))}
              </nav>

              {/* Drawer Account Footer */}
              <div className="px-3 pt-3 border-t border-white/10 space-y-2 flex-shrink-0">
                <div className="flex items-center gap-2.5 px-2">
                  <span className="h-9 w-9 rounded-full bg-[#2048DD] text-white text-xs font-bold flex items-center justify-center flex-shrink-0">
                    {initials}
                  </span>
                  <div className="min-w-0 flex-1 leading-tight">
                    <p className="text-xs font-semibold text-white truncate">
                      {isTa ? 'குடும்பக் கணக்கு' : 'Family workspace'}
                    </p>
                    <p className="text-[11px] text-[#C7D4F4]/70 truncate">{user?.email}</p>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => {
                    setDrawerOpen(false);
                    void logout();
                  }}
                  className="w-full flex items-center gap-3 px-3 rounded-lg text-[13.5px] font-medium min-h-[44px] text-[#C7D4F4] hover:bg-white/10 hover:text-white transition-colors"
                >
                  <LogOut className="w-[18px] h-[18px]" aria-hidden="true" />
                  <span>{isTa ? 'வெளியேறு' : 'Sign Out'}</span>
                </button>
              </div>
            </aside>
          </div>,
          document.body,
        )}
    </>
  );
}
