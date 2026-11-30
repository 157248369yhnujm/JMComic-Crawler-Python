import { useSyncExternalStore } from 'react';
import { api, ApiError } from '../api/client';
import type { LocalAlbum, TagSyncStatus } from '../types/models';
import { buildAlbumTagSet, normalizeTagToken } from '../utils/tagLogic';
import { onTaskCompleted } from './transferStore';
import { removeRecentReading } from './bookmarkStore';
import { pruneLocalSelection } from './selectionStore';
import { invalidateViewCache } from './viewCacheStore';
import { invalidateLocalCoverCache } from '../utils/coverLoader';
import { localBookKey } from '../utils/format';

export interface LibrarySnapshot {
  albums: LocalAlbum[];
  ownedIds: Set<string>;
  albumById: Map<string, LocalAlbum>;
  loading: boolean;
  loadedOnce: boolean;
  unavailable: boolean;
  error: string | null;
  totalPages: number;
  totalBytes: number;
  readCount: number;
  tagSync: TagSyncStatus;
}

let state: LibrarySnapshot = {
  albums: [],
  ownedIds: new Set(),
  albumById: new Map(),
  loading: false,
  loadedOnce: false,
  unavailable: false,
  error: null,
  totalPages: 0,
  totalBytes: 0,
  readCount: 0,
  tagSync: {
    running: false,
    total: 0,
    done: 0,
    failed: 0,
    current: '',
    error: '',
  },
};

const searchBlobCache = new WeakMap<LocalAlbum, string>();
export const albumTagSetCache = new WeakMap<object, Set<string>>();

const listeners = new Set<() => void>();
let activeAbort: AbortController | null = null;
let requestSeq = 0;
let tagSyncTimer: ReturnType<typeof setTimeout> | null = null;
let completionRefreshTimer: ReturnType<typeof setTimeout> | null = null;

function emit() {
  for (const fn of listeners) fn();
}

function buildSearchBlob(album: LocalAlbum): string {
  const cached = searchBlobCache.get(album);
  if (cached !== undefined) return cached;

  const parts: string[] = [];
  if (album.album_title) parts.push(album.album_title);
  if (album.title && album.title !== album.album_title) parts.push(album.title);
  if (album.album_id) {
    parts.push(album.album_id);
    parts.push(`jm${album.album_id}`);
  }
  for (const t of album.tags || []) parts.push(t);
  for (const ts of album.tag_search || []) parts.push(ts);

  const normalized = normalizeTagToken(parts.join(' '));
  searchBlobCache.set(album, normalized);
  return normalized;
}

export function getAlbumSearchBlob(album: LocalAlbum): string {
  return buildSearchBlob(album);
}

function indexAlbums(albums: LocalAlbum[]) {
  const ownedIds = new Set<string>();
  const albumById = new Map<string, LocalAlbum>();
  let totalPages = 0;
  let totalBytes = 0;
  let readCount = 0;

  for (const album of albums) {
    if (album.album_id) {
      if (album.local_available) ownedIds.add(String(album.album_id));
      albumById.set(String(album.album_id), album);
    }
    totalPages += album.image_count || 0;
    totalBytes += album.total_size_bytes || 0;
    if (album.last_read_at) readCount += 1;
    // Warm tag set & search blob asynchronously or lazily
    albumTagSetCache.set(album, buildAlbumTagSet(album));
    buildSearchBlob(album);
  }

  return { ownedIds, albumById, totalPages, totalBytes, readCount };
}

function pruneSelections(albums: LocalAlbum[]) {
  pruneLocalSelection(new Set(albums.map(localBookKey)));
}

export async function deleteLocalBooks(books: Array<{ album_id?: string; album_title?: string }>) {
  const result = await api.deleteLocalAlbums(books);
  if (!result.deleted_count) return result;
  const deleted: Array<{ album_id?: string | null; album_title?: string; directory?: string | null }> =
    result.deleted_items ?? (result.deleted_count === books.length ? books : []);
  const ids = new Set(deleted.flatMap((book) => book.album_id ? [book.album_id] : []));
  const directories = new Set(deleted.flatMap((book) => book.directory ? [book.directory] : []));
  const unnamedTitles = new Set(deleted.flatMap((book) => !book.album_id && book.album_title ? [book.album_title] : []));
  for (const id of ids) invalidateLocalCoverCache(id);
  removeRecentReading((entry) => {
    if (entry.id && ids.has(entry.id)) return true;
    const dir = entry.dir || '';
    return directories.has(dir) || unnamedTitles.has(dir) ||
      (dir.startsWith('zip:') && ids.has(dir.slice(4)));
  });
  invalidateViewCache('random:');
  const albums = state.albums.filter((album) => album.album_id
    ? !ids.has(album.album_id) : !unnamedTitles.has(album.album_title));
  state = { ...state, albums, ...indexAlbums(albums) };
  pruneSelections(albums);
  emit();
  void loadLocalLibrary({ force: false });
  return result;
}

export async function loadLocalLibrary(options: { force?: boolean } = {}): Promise<LocalAlbum[]> {
  const seq = ++requestSeq;
  if (activeAbort) {
    activeAbort.abort();
  }
  const controller = new AbortController();
  activeAbort = controller;

  state = { ...state, loading: true, error: null };
  emit();

  try {
    const res = await api.getLocalAlbums(
      { force: options.force ? '1' : '0' },
      { signal: controller.signal, timeout: options.force ? 90_000 : 30_000 }
    );

    if (seq !== requestSeq) return state.albums;

    const albums = Array.isArray(res?.albums) ? res.albums : [];
    const indexed = indexAlbums(albums);
    state = {
      ...state,
      albums,
      ...indexed,
      loading: false,
      loadedOnce: true,
      unavailable: false,
      error: null,
    };
    pruneSelections(albums);
    emit();
    return albums;
  } catch (err) {
    if (err instanceof ApiError && err.code === 'ABORTED') {
      return state.albums;
    }
    if (seq !== requestSeq) return state.albums;
    const unavailable =
      err instanceof ApiError &&
      (err.httpStatus === 503 || err.code === 'LIBRARY_UNAVAILABLE');
    state = {
      ...state,
      loading: false,
      unavailable,
      error: err instanceof Error ? err.message : '读取书架失败',
    };
    emit();
    return state.albums;
  } finally {
    if (activeAbort === controller) {
      activeAbort = null;
    }
  }
}

export function findLocalBook(keyOrId: string): LocalAlbum | null {
  if (!keyOrId) return null;
  const clean = keyOrId.trim();
  const byId = state.albumById.get(clean);
  if (byId) return byId;

  for (const a of state.albums) {
    if (a.album_title === clean || a.title === clean) return a;
    const dirBase = a.album_dir ? a.album_dir.split(/[\\/]/).filter(Boolean).pop() : '';
    if (dirBase && dirBase === clean) return a;
  }
  return null;
}

export async function startLibraryTagSync(payload: { album_ids?: string[]; force?: boolean } = {}) {
  let res;
  try {
    res = await api.syncTags(payload);
  } catch (error) {
    if (!(error instanceof ApiError) || error.httpStatus !== 409) throw error;
    const status = await api.getTagSyncStatus({ timeout: 10_000 });
    state = { ...state, tagSync: status };
    emit();
    if (status.running) scheduleTagSyncPoll();
    else void loadLocalLibrary({ force: false });
    return { total: status.total };
  }
  if (!res.total || res.total === 0) {
    return res;
  }
  state = {
    ...state,
    tagSync: {
      running: true,
      total: res.total,
      done: 0,
      failed: 0,
      current: '',
      error: '',
    },
  };
  emit();
  scheduleTagSyncPoll();
  return res;
}

function scheduleTagSyncPoll(failures = 0) {
  if (tagSyncTimer) clearTimeout(tagSyncTimer);
  tagSyncTimer = setTimeout(async () => {
    tagSyncTimer = null;
    try {
      const status = await api.getTagSyncStatus({ timeout: 10_000 });
      const wasRunning = state.tagSync.running;
      state = { ...state, tagSync: status };
      emit();

      if (status.running) {
        scheduleTagSyncPoll();
      } else if (wasRunning) {
        // Non-destructive store update — never hijacks active route!
        void loadLocalLibrary({ force: false });
      }
    } catch (error) {
      if (failures < 2) {
        scheduleTagSyncPoll(failures + 1);
        return;
      }
      state = {
        ...state,
        tagSync: { ...state.tagSync, running: false,
          error: error instanceof Error ? error.message : '无法查询标签同步进度' },
      };
      emit();
    }
  }, 1800);
}

// Automatically refresh local shelf in memory when a download task completes
onTaskCompleted(() => {
  if (completionRefreshTimer) clearTimeout(completionRefreshTimer);
  completionRefreshTimer = setTimeout(() => {
    completionRefreshTimer = null;
    void loadLocalLibrary({ force: false });
  }, 450);
});

export function subscribeLibrary(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function getLibrarySnapshot(): LibrarySnapshot {
  return state;
}

export function useLibrary(): LibrarySnapshot {
  return useSyncExternalStore(subscribeLibrary, getLibrarySnapshot, getLibrarySnapshot);
}
