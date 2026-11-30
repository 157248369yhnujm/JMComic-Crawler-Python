import { useSyncExternalStore } from 'react';
import { api } from '../api/client';

export interface AuthSnapshot {
  initialized: boolean;
  loggedIn: boolean;
  username: string | null;
  loading: boolean;
  favoriteVersion: number;
}

let state: AuthSnapshot = {
  initialized: false,
  loggedIn: false,
  username: null,
  loading: false,
  favoriteVersion: 0,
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

let authRequest = 0;

function applyAccount(loggedIn: boolean, username: string | null) {
  const changed = state.loggedIn !== loggedIn || state.username !== username;
  if (changed || !loggedIn) favoriteCache.clear();
  setState({
    initialized: true, loggedIn, username, loading: false,
    favoriteVersion: state.favoriteVersion + Number(changed),
  });
}

export async function checkAuthStatus(): Promise<AuthSnapshot> {
  if (state.loading) return state;
  const request = ++authRequest;
  try {
    const res = await api.loginStatus();
    if (request === authRequest) {
      applyAccount(Boolean(res.logged_in), res.logged_in ? res.username || null : null);
    }
  } catch {
    if (request === authRequest) setState({ initialized: true });
  }
  return state;
}

export async function loginAccount(username: string, password: string): Promise<void> {
  const request = ++authRequest;
  setState({ loading: true });
  try {
    const res = await api.login(username, password);
    if (request === authRequest) applyAccount(true, res.username || username.trim());
  } catch (error) {
    if (request === authRequest) setState({ loading: false });
    throw error;
  }
}

export async function logoutAccount(): Promise<void> {
  const request = ++authRequest;
  setState({ loading: true });
  try {
    await api.logout();
    if (request === authRequest) applyAccount(false, null);
  } catch (error) {
    if (request === authRequest) setState({ loading: false });
    throw error;
  }
}

export function getCachedFavorite(albumId: string): boolean | undefined {
  return favoriteCache.get(String(albumId));
}

export function setCachedFavorite(albumId: string, favorited: boolean) {
  if (favoriteCache.get(String(albumId)) === favorited) return;
  favoriteCache.set(String(albumId), favorited);
  setState({ favoriteVersion: state.favoriteVersion + 1 });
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
