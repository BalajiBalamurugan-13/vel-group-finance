/**
 * VEL Finance — Mobile Layout (Cobalt)
 * ─────────────────────────────────────────────────────────────────────────────
 * Compact top header with left hamburger drawer + scrollable content.
 * Bottom navigation and "More" menu have been removed per approved Cobalt UX.
 */
import { Outlet } from 'react-router-dom';
import { MobileHeader } from '@/components/layout/MobileHeader';

export function MobileLayout() {
  return (
    <div className="mobile-layout-root">
      <MobileHeader />

      <main
        className="mobile-layout-content vel-content-area"
        id="main-content"
        tabIndex={-1}
        aria-label="Main content"
      >
        <Outlet />
      </main>
    </div>
  );
}
