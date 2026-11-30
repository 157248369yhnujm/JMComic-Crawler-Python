import { useSyncExternalStore } from 'react';
import type { ReaderBookmark, RecentReadingEntry } from '../types/models';

const BOOKMARK_PREFIX = 'jmreader2_';
const RECENT_KEY = 'inkroom-recent';
const MAX_RECENT = 14;

let version = 0;
const listeners = new Set<() => void>();

function emit() {
  version += 1;
  for (const fn of listeners) fn();
}

function readJson<T>(key: string): T | null {
  try {
    if (typeof localStorage === 'undefined') return null;
    const raw = localStorage.getItem(key);
    return raw ? (JSON.parse(raw) as T) : null;
  } catch {
    return null;
  }
}

function writeJson(key: string, value: unknown) {
  try {
    if (typeof localStorage === 'undefined') return;
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // ignore storage quota errors
  }
}

export function readBookmark(storageKey: string): ReaderBookmark | null {
  if (!storageKey) return null;
  const data = readJson<ReaderBookmark>(BOOKMARK_PREFIX + storageKey);
  if (!data || typeof data !== 'object') return null;
  const curPg = Number(data.curPg);
  if (!Number.isFinite(curPg) || curPg < 0) return null;
  return {
    photoId: data.photoId ? String(data.photoId) : undefined,
    chapter: data.chapter ? String(data.chapter) : undefined,
    curPg: Math.floor(curPg),
    totalPg: data.totalPg ? Number(data.totalPg) : undefined,
    updatedAt: data.updatedAt ? Number(data.updatedAt) : 0,
  };
}

/**
 * Unifies online (`123`), local ZIP (`local_zip:123`), and local directory (`local_<dir>`)
 * bookmarks by selecting the most recently updated bookmark (or highest page if timestamps tie).
 */
export function getUnifiedBookmark(options: {
  albumId?: string | null;
  dirName?: string | null;
}): (ReaderBookmark & { sourceKey: string }) | null {
  const candidates: Array<ReaderBookmark & { sourceKey: string }> = [];
  const aid = options.albumId ? String(options.albumId) : '';
  const dir = options.dirName ? String(options.dirName) : '';

  const keysToCheck: string[] = [];
  if (aid) {
    keysToCheck.push(`local_zip:${aid}`, aid);
  }
  if (dir) {
    keysToCheck.push(dir.startsWith('zip:') ? `local_${dir}` : `local_${dir}`);
  }

  const seen = new Set<string>();
  for (const k of keysToCheck) {
    if (!k || seen.has(k)) continue;
    seen.add(k);
    const bm = readBookmark(k);
    if (bm) {
      candidates.push({ ...bm, sourceKey: k });
    }
  }

  if (candidates.length === 0) return null;
  candidates.sort(
    (a, b) => (b.updatedAt || 0) - (a.updatedAt || 0) || b.curPg - a.curPg
  );
  return candidates[0];
}

export function writeBookmark(storageKey: string, bookmark: ReaderBookmark, mirrorKeys: string[] = []) {
  if (!storageKey) return;
  const payload: ReaderBookmark = {
    ...bookmark,
    curPg: Math.max(0, Math.floor(Number(bookmark.curPg) || 0)),
    updatedAt: bookmark.updatedAt ?? Date.now(),
  };
  writeJson(BOOKMARK_PREFIX + storageKey, payload);
  for (const mirror of mirrorKeys) {
    if (mirror && mirror !== storageKey) {
      writeJson(BOOKMARK_PREFIX + mirror, payload);
    }
  }
  emit();
}

export function readRecentReadings(): RecentReadingEntry[] {
  const list = readJson<RecentReadingEntry[]>(RECENT_KEY);
  if (!Array.isArray(list)) return [];
  return list.filter(
    (item) => item && typeof item === 'object' && typeof item.href === 'string' && Boolean(item.title)
  );
}

export function recordRecentReading(entry: Omit<RecentReadingEntry, 'updatedAt'> & { updatedAt?: number }) {
  const current = readRecentReadings();
  const updated: RecentReadingEntry = {
    ...entry,
    curPg: Math.max(0, Math.floor(Number(entry.curPg) || 0)),
    totalPg: Math.max(1, Math.floor(Number(entry.totalPg) || 1)),
    updatedAt: entry.updatedAt ?? Date.now(),
  };

  const deduplicated = current.filter((item) => {
    if (item.key && updated.key && item.key === updated.key) return false;
    if (item.id && updated.id && item.id === updated.id) return false;
    return true;
  });

  writeJson(RECENT_KEY, [updated, ...deduplicated].slice(0, MAX_RECENT));
  emit();
}

export function removeRecentReading(predicate: (item: RecentReadingEntry) => boolean) {
  const current = readRecentReadings();
  const next = current.filter((item) => !predicate(item));
  if (next.length !== current.length) {
    writeJson(RECENT_KEY, next);
    emit();
  }
}

if (typeof window !== 'undefined') {
  window.addEventListener('storage', (e) => {
    if (!e.key || e.key === RECENT_KEY || e.key.startsWith(BOOKMARK_PREFIX)) {
      emit();
    }
  });
}

function subscribeBookmarks(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function getBookmarkVersion(): number {
  return version;
}

export function useBookmarkVersion(): number {
  return useSyncExternalStore(subscribeBookmarks, getBookmarkVersion, getBookmarkVersion);
}
