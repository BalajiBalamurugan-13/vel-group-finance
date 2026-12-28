import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react';
import { queryClient } from '@/lib/queryClient';
import { authApi } from './authApi';
import {
  AUTH_UNAUTHORIZED_EVENT,
  authStorage,
  type AuthUser,
} from './authStorage';

interface AuthContextValue {
  user: AuthUser | null;
  isAuthenticated: boolean;
  isBootstrapping: boolean;
  authNotice: string | null;
  login: (email: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  clearAuthNotice: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [isBootstrapping, setIsBootstrapping] = useState<boolean>(true);
  const [authNotice, setAuthNotice] = useState<string | null>(null);

  const clearSessionState = useCallback((notice?: string) => {
    authStorage.clear();
    setUser(null);
    queryClient.clear();
    if (notice) setAuthNotice(notice);
  }, []);

  // Validate persisted session on initial load (auto-refresh if expired)
  useEffect(() => {
    let active = true;

    async function bootstrap() {
      const stored = authStorage.get();
      if (!stored) {
        if (active) setIsBootstrapping(false);
        return;
      }

      try {
        let session = stored;
        if (authStorage.isExpired(stored)) {
          session = await authApi.refresh(stored.refresh_token);
          authStorage.set(session);
        }
        const verifiedUser = await authApi.me(session.access_token);
        if (active) {
          authStorage.set({ ...session, user: verifiedUser });
          setUser(verifiedUser);
        }
      } catch {
        if (active) {
          clearSessionState('Session expired. Please sign in again.');
        }
      } finally {
        if (active) setIsBootstrapping(false);
      }
    }

    bootstrap();
    return () => {
      active = false;
    };
  }, [clearSessionState]);

  // React to global 401/unrecoverable-refresh events from Axios interceptor
  useEffect(() => {
    const onUnauthorized = (ev: Event) => {
      const detail = (ev as CustomEvent<{ reason?: string }>).detail;
      clearSessionState(detail?.reason || 'Your session expired. Please sign in again.');
    };
    window.addEventListener(AUTH_UNAUTHORIZED_EVENT, onUnauthorized);
    return () => window.removeEventListener(AUTH_UNAUTHORIZED_EVENT, onUnauthorized);
  }, [clearSessionState]);

  const login = useCallback(async (email: string, password: string) => {
    const session = await authApi.login(email, password);
    queryClient.clear();
    authStorage.set(session);
    setAuthNotice(null);
    setUser(session.user);
  }, []);

  const logout = useCallback(async () => {
    const token = authStorage.getAccessToken();
    clearSessionState();
    await authApi.logout(token);
  }, [clearSessionState]);

  const clearAuthNotice = useCallback(() => setAuthNotice(null), []);

  const value = useMemo<AuthContextValue>(
    () => ({
      user,
      isAuthenticated: Boolean(user),
      isBootstrapping,
      authNotice,
      login,
      logout,
      clearAuthNotice,
    }),
    [user, isBootstrapping, authNotice, login, logout, clearAuthNotice],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error('useAuth must be used inside AuthProvider');
  }
  return ctx;
}
