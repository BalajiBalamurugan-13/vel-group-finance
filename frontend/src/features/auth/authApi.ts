/**
 * VEL Finance — Auth API (raw axios to avoid interceptor recursion)
 */
import axios from 'axios';
import { getEnvConfig } from '@/config/env';
import type { ApiResponse } from '@/types/common';
import type { AuthSession, AuthUser } from './authStorage';

const authHttp = axios.create({
  baseURL: getEnvConfig().apiBaseUrl,
  timeout: 15_000,
  headers: {
    'Content-Type': 'application/json',
    Accept: 'application/json',
  },
});

function extractMessage(err: unknown, fallback: string): string {
  if (axios.isAxiosError(err)) {
    const data = err.response?.data as Record<string, unknown> | undefined;
    if (data && typeof data['message'] === 'string') return data['message'];
    if (err.response?.status === 401) return 'Invalid email or password.';
    if (err.response?.status === 403) return 'This account is not authorized to access VEL Group Finance.';
    if (!err.response) return 'Unable to connect to the server. Please check your internet connection.';
  }
  return fallback;
}

export const authApi = {
  login: async (email: string, password: string): Promise<AuthSession> => {
    try {
      const { data } = await authHttp.post<ApiResponse<AuthSession>>('/auth/login', {
        email: email.trim().toLowerCase(),
        password,
      });
      return data.data;
    } catch (err) {
      throw new Error(extractMessage(err, 'Sign in failed. Please try again.'));
    }
  },

  refresh: async (refreshToken: string): Promise<AuthSession> => {
    const { data } = await authHttp.post<ApiResponse<AuthSession>>('/auth/refresh', {
      refresh_token: refreshToken,
    });
    return data.data;
  },

  me: async (accessToken: string): Promise<AuthUser> => {
    const { data } = await authHttp.get<ApiResponse<AuthUser>>('/auth/me', {
      headers: { Authorization: `Bearer ${accessToken}` },
    });
    return data.data;
  },

  logout: async (accessToken: string | null): Promise<void> => {
    try {
      await authHttp.post(
        '/auth/logout',
        {},
        accessToken ? { headers: { Authorization: `Bearer ${accessToken}` } } : undefined,
      );
    } catch {
      // Always clear local session even if backend is offline during sign-out
    }
  },
};
