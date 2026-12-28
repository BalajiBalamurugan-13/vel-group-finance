/**
 * VEL Finance — Client Auth Session Storage
 * ------------------------------------------
 * Persists only the signed-in user's short-lived Supabase session tokens.
 * NEVER stores passwords or service-role credentials.
 */

export interface AuthUser {
  id: string;
  email: string;
}

export interface AuthSession {
  access_token: string;
  refresh_token: string;
  expires_at?: number | null; // Unix epoch seconds
  expires_in?: number | null;
  user: AuthUser;
}

const STORAGE_KEY = 'vel_finance_auth_session';
export const AUTH_UNAUTHORIZED_EVENT = 'vel-auth-unauthorized';

export const authStorage = {
  get(): AuthSession | null {
    try {
      const raw = window.localStorage.getItem(STORAGE_KEY);
      if (!raw) return null;
      const parsed = JSON.parse(raw) as Partial<AuthSession>;
      if (!parsed.access_token || !parsed.refresh_token || !parsed.user?.email) {
        return null;
      }
      return parsed as AuthSession;
    } catch {
      return null;
    }
  },

  set(session: AuthSession): void {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(session));
    } catch {
      // Ignore storage quota errors
    }
  },

  clear(): void {
    try {
      window.localStorage.removeItem(STORAGE_KEY);
    } catch {
      // Ignore
    }
  },

  getAccessToken(): string | null {
    return authStorage.get()?.access_token ?? null;
  },

  isExpired(session: AuthSession, skewSeconds = 30): boolean {
    if (!session.expires_at) return false;
    return Date.now() / 1000 >= session.expires_at - skewSeconds;
  },
};

export function emitUnauthorizedEvent(reason?: string): void {
  window.dispatchEvent(new CustomEvent(AUTH_UNAUTHORIZED_EVENT, { detail: { reason } }));
}
