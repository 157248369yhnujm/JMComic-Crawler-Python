import { useSyncExternalStore } from 'react';
import { api } from '../api/client';

export interface AuthSnapshot {
  initialized: boolean;
  loggedIn: boolean;
  username: string | null;
  loading: boolean;
}

let state: AuthSnapshot = {
  initialized: false,
  loggedIn: false,
  username: null,
  loading: false,
};

const favoriteCache = new Map<string, boolean>();
const listeners = new Set<() => void>();

function emit() {
  for (const fn of listeners) fn();
}

function setState(patch: Partial<AuthSnapshot>) {
  state = { ...state, ...patch };
  emit();
}

export async function checkAuthStatus(): Promise<AuthSnapshot> {
  try {
    const res = await api.loginStatus();
    setState({
      initialized: true,
      loggedIn: Boolean(res.logged_in),
      username: res.username || null,
    });
  } catch {
    setState({ initialized: true });
  }
  return state;
}

export async function loginAccount(username: string, password: string): Promise<void> {
  setState({ loading: true });
  try {
    const res = await api.login(username, password);
    favoriteCache.clear();
    setState({
      initialized: true,
      loggedIn: true,
      username: res.username || username.trim(),
      loading: false,
    });
  } catch (err) {
    setState({ loading: false });
    throw err;
  }
}

export async function logoutAccount(): Promise<void> {
  setState({ loading: true });
  try {
    await api.logout();
  } finally {
    favoriteCache.clear();
    setState({
      initialized: true,
      loggedIn: false,
      username: null,
      loading: false,
    });
  }
}

export function getCachedFavorite(albumId: string): boolean | undefined {
  return favoriteCache.get(String(albumId));
}

export function setCachedFavorite(albumId: string, favorited: boolean) {
  favoriteCache.set(String(albumId), favorited);
  emit();
}

export function subscribeAuth(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function getAuthSnapshot(): AuthSnapshot {
  return state;
}

export function useAuth(): AuthSnapshot {
  return useSyncExternalStore(subscribeAuth, getAuthSnapshot, getAuthSnapshot);
}
