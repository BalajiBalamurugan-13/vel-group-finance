/**
 * VEL Finance — Sidebar Component (Desktop, Cobalt)
 * ─────────────────────────────────────────────────────────────────────────────
 * Deep navy (#111C43) navigation rail with original gold VEL logo,
 * grouped sections, active #203E84 highlight with #5B80FF accent bar,
 * and collapsible state persisted in localStorage.
 */
import { NavLink } from 'react-router-dom';
import {
  LayoutDashboard,
  Users,
  UserCheck,
  ReceiptText,
  TrendingUp,
  ShieldAlert,
  FileBadge,
  MapPin,
  Printer,
  Settings,
  ChevronLeft,
  ChevronRight,
  LogOut,
} from 'lucide-react';
import velLogo from '@/assets/Vel finance logo white.png';
import { cn } from '@/lib/cn';
import { ROUTES } from '@/constants';
import { STORAGE_KEYS } from '@/utils';
import { useLocalStorage } from '@/hooks';
import { useLanguage } from '@/i18n';
import { useAuth } from '@/features/auth';
import type { NavItem } from '@/types';

interface NavSection {
  title: string;
  items: NavItem[];
}

export function Sidebar() {
  const { t, language } = useLanguage();
  const { user, logout } = useAuth();
  const isTa = language === 'ta';
  const [isCollapsed, setIsCollapsed] = useLocalStorage<boolean>(
    STORAGE_KEYS.SIDEBAR_COLLAPSED,
    false,
  );

  const sections: NavSection[] = [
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
    <aside
      className={cn(
        'flex flex-col h-full bg-[#111C43] text-[#C7D4F4] flex-shrink-0 transition-[width] duration-200 overflow-hidden',
        isCollapsed ? 'w-[72px]' : 'w-[248px]',
      )}
      aria-label="Primary navigation"
    >
      {/* Brand */}
      <div className={cn('h-16 flex items-center flex-shrink-0', isCollapsed ? 'justify-center px-2' : 'px-5')}>
        <div className="flex items-center gap-2.5 overflow-hidden min-w-0">
          <img
            src={velLogo}
            alt="VEL Finance"
            className="h-10 w-10 object-contain flex-shrink-0"
          />
          {!isCollapsed && (
            <div className="leading-tight whitespace-nowrap overflow-hidden">
              <p className="text-[16px] font-bold tracking-tight text-white">VEL Finance</p>
              <p className="text-[10px] font-semibold tracking-[0.14em] uppercase text-[#C7D4F4]/75">
                Group Finance
              </p>
            </div>
          )}
        </div>
      </div>

      {/* Grouped Navigation */}
      <nav className="flex-1 overflow-y-auto px-3 pb-3 space-y-4" aria-label="Main">
        {sections.map((section) => (
          <div key={section.title}>
            {!isCollapsed && (
              <p className="px-3 pb-1.5 pt-2 text-[10px] font-bold uppercase tracking-[0.12em] text-[#C7D4F4]/55">
                {section.title}
              </p>
            )}
            <div className="space-y-0.5">
              {section.items.map((item) => (
                <SidebarItem key={item.path} item={item} isCollapsed={isCollapsed} />
              ))}
            </div>
          </div>
        ))}
      </nav>

      {/* Account Footer + Collapse */}
      <div className="border-t border-white/10 p-3 space-y-1.5 flex-shrink-0">
        {!isCollapsed && (
          <div className="flex items-center gap-2.5 px-2 py-1.5">
            <span className="h-8 w-8 rounded-full bg-[#2048DD] text-white text-xs font-bold flex items-center justify-center flex-shrink-0">
              {initials}
            </span>
            <div className="min-w-0 flex-1 leading-tight">
              <p className="text-xs font-semibold text-white truncate">
                {isTa ? 'குடும்பக் கணக்கு' : 'Family workspace'}
              </p>
              <p className="text-[11px] text-[#C7D4F4]/70 truncate">
                {user?.email || (isTa ? 'தனியார் கணக்கு' : 'Private account')}
              </p>
            </div>
          </div>
        )}

        <button
          type="button"
          onClick={() => void logout()}
          title={isTa ? 'வெளியேறு' : 'Sign Out'}
          aria-label={isTa ? 'வெளியேறு' : 'Sign Out'}
          className={cn(
            'w-full flex items-center gap-3 px-3 rounded-lg text-[13px] font-medium min-h-[42px]',
            'text-[#C7D4F4]/85 hover:bg-white/10 hover:text-white transition-colors',
            isCollapsed && 'justify-center px-0',
          )}
        >
          <LogOut className="w-[18px] h-[18px] flex-shrink-0" aria-hidden="true" />
          {!isCollapsed && <span>{isTa ? 'வெளியேறு' : 'Sign Out'}</span>}
        </button>

        <button
          type="button"
          onClick={() => setIsCollapsed(!isCollapsed)}
          className={cn(
            'w-full flex items-center gap-3 px-3 rounded-lg text-[12px] font-medium min-h-[38px]',
            'text-[#C7D4F4]/65 hover:bg-white/10 hover:text-white transition-colors',
            isCollapsed && 'justify-center px-0',
          )}
          aria-label={t('nav.collapse')}
          title={t('nav.collapse')}
        >
          {isCollapsed ? (
            <ChevronRight className="w-4 h-4 flex-shrink-0" />
          ) : (
            <>
              <ChevronLeft className="w-4 h-4 flex-shrink-0" />
              <span>{t('nav.collapse')}</span>
            </>
          )}
        </button>
      </div>
    </aside>
  );
}

interface SidebarItemProps {
  item: NavItem;
  isCollapsed: boolean;
}

function SidebarItem({ item, isCollapsed }: SidebarItemProps) {
  const Icon = item.icon;

  return (
    <NavLink
      to={item.path}
      title={item.label}
      aria-label={item.label}
      className={({ isActive }) =>
        cn(
          'relative flex items-center gap-3 px-3 rounded-lg text-[13.5px] min-h-[44px] transition-colors',
          isActive
            ? 'bg-[#203E84] text-white font-semibold'
            : 'text-[#C7D4F4] font-medium hover:bg-white/10 hover:text-white',
          isCollapsed && 'justify-center px-0',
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
          {!isCollapsed && (
            <span className="overflow-hidden whitespace-nowrap truncate">
              {item.label}
            </span>
          )}
        </>
      )}
    </NavLink>
  );
}
