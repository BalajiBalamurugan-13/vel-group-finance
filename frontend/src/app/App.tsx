/**
 * VEL Finance — Root Application Component
 */
import { RouterProvider } from 'react-router-dom';
import { Loader2 } from 'lucide-react';
import { Providers } from './providers';
import { router } from '@/routes/router';
import { LoginPage, useAuth } from '@/features/auth';

function AuthGate() {
  const { isAuthenticated, isBootstrapping } = useAuth();

  if (isBootstrapping) {
    return (
      <div className="min-h-[100dvh] bg-background flex flex-col items-center justify-center gap-3 text-secondary-500">
        <Loader2 className="h-7 w-7 animate-spin text-primary-600" />
        <p className="text-xs font-medium">Checking session…</p>
      </div>
    );
  }

  if (!isAuthenticated) {
    return <LoginPage />;
  }

  return <RouterProvider router={router} />;
}

export function App() {
  return (
    <Providers>
      <AuthGate />
    </Providers>
  );
}
